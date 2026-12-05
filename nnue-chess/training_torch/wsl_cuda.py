"""Import this before torch.

On this WSL installation a Linux NVIDIA driver package is installed next to
the Windows driver that WSL provides. The Windows driver then picks up the
Linux copy of libnvidia-ptxjitcompiler (an older version), and the first GPU
call of PyTorch crashes with a segmentation fault. Loading the matching file
from the Windows driver folder first prevents that, for this process only.
Nothing on the system is changed. On other machines this does nothing.
"""

import ctypes
import glob
import os


def preload_matching_jit_compiler():
    for libcuda in glob.glob("/usr/lib/wsl/drivers/*/libcuda.so.1.1"):
        jit = os.path.join(os.path.dirname(libcuda), "libnvidia-ptxjitcompiler.so.1")
        if os.path.exists(jit):
            ctypes.CDLL(jit, mode=ctypes.RTLD_GLOBAL)
            return jit
    return None


preload_matching_jit_compiler()
