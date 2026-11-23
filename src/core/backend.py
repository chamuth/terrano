import numpy as np
import sys

import os


def _use_bundled_cuda():
    """
    GPU builds (packaging/build.py --gpu) ship the CUDA runtime and NVRTC in <app>/cuda, so users need only
    an NVIDIA driver. Point CuPy at them before it loads; a no-op when running from source.
    """
    cuda = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "cuda")
    if not os.path.isdir(cuda):
        return None
    if sys.platform == "win32":
        bin_dir = os.path.join(cuda, "bin")
        os.environ["CUDA_PATH"] = cuda
        # NVRTC loads nvrtc-builtins through the normal search path, which add_dll_directory doesn't cover
        os.environ["PATH"] = bin_dir + os.pathsep + os.environ.get("PATH", "")
        os.add_dll_directory(bin_dir)
    else:
        import ctypes
        lib = os.path.join(cuda, "lib")
        os.environ["CUDA_PATH"] = cuda
        # Loaded globally first, so CuPy's and NVRTC's dlopen by soname find these copies
        for name in sorted(os.listdir(lib), key=lambda n: ("builtins" not in n, "cudart" not in n)):
            try:
                ctypes.CDLL(os.path.join(lib, name), mode=ctypes.RTLD_GLOBAL)
            except OSError as e:
                print(f"Could not load bundled {name}: {e}")
    return cuda


def _use_bundled_headers(cuda):
    """
    CUDA 12.2+ fp16 headers need the runtime headers, which CuPy finds only through pip metadata (absent in a
    build): point its lookup at <app>/cuda/include before the first kernel compiles.
    """
    include = os.path.join(cuda, "include")
    if os.path.isdir(include):
        import cupy._environment
        cupy._environment._get_include_dir_from_conda_or_wheel = lambda major, minor: [include]


_BUNDLED_CUDA = _use_bundled_cuda()

# Try to import cupy and perform a smoke test
try:
    # Check for environment variable to force CPU usage
    if os.environ.get("TERRANO_NO_CUDA", "0") == "1":
        raise ImportError("CUDA disabled by user")
    import cupy as cp
    if _BUNDLED_CUDA:
        _use_bundled_headers(_BUNDLED_CUDA)
    # Smoke test: Verify we can actually use the GPU
    # This catches incorrect installations (e.g. missing CUDA DLLs)
    dev_count = cp.cuda.runtime.getDeviceCount()
    if dev_count > 0:
        # Perform a dummy allocation and operation to ensure memory and libraries (NVRTC) are accessible
        # Note: NVRTC is often lazy loaded, so we force a kernel compile/execution here.
        # Simple array creation
        t = cp.array([1.0])
        # Simple operation to trigger kernel compilation
        res = t + t
        # Synchronize to ensure it actually ran
        cp.cuda.Stream.null.synchronize()
        
        HAS_CUPY = True
        print(f"CuPy available. Found {dev_count} device(s). Using GPU acceleration.")
    else:
        HAS_CUPY = False
        print("CuPy installed but no CUDA devices found. Falling back to CPU.")
except Exception as e:
    # Catch ImportError, RuntimeError (missing DLLs), etc.
    HAS_CUPY = False
    if str(e) == "CUDA disabled by user":
         print("CUDA disabled by user. Using CPU backend.")
    else:
        import traceback
        print(f"CuPy initialization failed: {e}")
        if not isinstance(e, ModuleNotFoundError):    # CPU builds and installs simply have no CuPy
            traceback.print_exc()
        print("Falling back to CPU (NumPy).")

# Select backend
if HAS_CUPY:
    xp = cp
    import cupyx.scipy.ndimage as ndimage
else:
    xp = np
    import scipy.ndimage as ndimage

def get_backend():
    return xp

def to_cpu(array):
    """
    Moves array to CPU (NumPy) if it's on GPU (CuPy).
    If it's already a NumPy array, returns it as is.
    """
    if HAS_CUPY and isinstance(array, cp.ndarray):
        return array.get()
    return array

def to_device(array):
    """
    Moves array to default Device (GPU) if CuPy is available.
    If CuPy is not available or array is already on device/numpy, handles appropriately.
    """
    if HAS_CUPY:
        return cp.asarray(array)
    return np.asarray(array)

def synchronize():
    """Wait for GPU to finish operations."""
    if HAS_CUPY:
        cp.cuda.Stream.null.synchronize()
