"""Fixed-lens-focus, variable-target-distance optical experiments (no Qt or SDK imports)."""

import os
import platform
import sys

# The Intel macOS OpenCL driver can crash in the checkerboard detector. Set the
# runtime option before OpenCV initializes it, including in its worker threads.
if sys.platform == "darwin" and platform.machine() == "x86_64":
    os.environ.setdefault("OPENCV_OPENCL_RUNTIME", "disabled")

__version__ = "0.2.2"
