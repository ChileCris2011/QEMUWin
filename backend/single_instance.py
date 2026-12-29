from PyQt6.QtCore import QLockFile


def acquire_instance_lock(path="qemuwin.lock"):
    """Return a lock to keep while the app runs, or None if another instance has it.

    Two instances would not know about each other's VMs, and could start the
    same VM twice.
    """
    lock = QLockFile(path)
    # Only the end of its process makes a lock stale, never its age.
    lock.setStaleLockTime(0)

    if not lock.tryLock(0) and lock.error() == QLockFile.LockError.LockFailedError:
        return None
    return lock
