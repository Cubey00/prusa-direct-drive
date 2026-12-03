"""Reserve a run folder exclusively (no Qt).

Every run (Measure procedure, Tactile MNIST benchmark, point executor) writes into a folder that it
created itself, so two runs can never share one: `reserve(parent, name)` creates `parent/name` with
`mkdir(exist_ok=False)`, which the file system does atomically. If that name is taken (by an older
run, an empty folder, a file, or another run started in the same second) it tries `name_2`,
`name_3`, ... up to `MAX_TRIES`. Nothing that already exists is ever opened, emptied or written.

The folder name is the run id (`run.id` in run_manifest.json, `run_id` in the executor's
run_log.json/images.json)."""
from pathlib import Path

MAX_TRIES = 100


class ReserveError(OSError):
    pass


def candidates(name, max_tries=MAX_TRIES):
    """name, name_2, name_3, ... (max_tries names in all)."""
    yield name
    for n in range(2, max_tries + 1):
        yield f"{name}_{n}"


def reserve(parent, name, max_tries=MAX_TRIES):
    """Create and return a new, empty folder parent/name (or parent/name_N). The parent is made if
    needed. Raises ReserveError when no free name is found or the parent cannot be made."""
    parent = Path(parent)
    try:
        parent.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise ReserveError(f"Cannot create {parent}: {e}") from e
    last = None
    for candidate in candidates(name, max_tries):
        folder = parent / candidate
        try:
            folder.mkdir(exist_ok=False)
        except FileExistsError as e:
            last = e
            continue
        except OSError as e:
            raise ReserveError(f"Cannot create {folder}: {e}") from e
        return folder
    raise ReserveError(f"No free run folder name: {name} up to {name}_{max_tries} all exist in {parent} "
                       f"({last})")


def require(folder):
    """The folder as a Path when it exists (a reserved run folder); else ReserveError. Writers call this
    instead of creating the folder, so a run never writes into a folder it did not reserve."""
    folder = Path(folder)
    if not folder.is_dir():
        raise ReserveError(f"The run folder {folder} does not exist (it must be reserved first)")
    return folder
