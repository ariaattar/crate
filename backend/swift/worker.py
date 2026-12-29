"""PyInstaller entry for the Swift host."""
import multiprocessing
import os

if __name__ == "__main__":
    multiprocessing.freeze_support()
    for var in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS", "VECLIB_MAXIMUM_THREADS"):
        os.environ[var] = "1"
    from app.swift_bridge import main
    raise SystemExit(main())
