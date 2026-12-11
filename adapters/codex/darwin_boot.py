"""Read Darwin's BOOT_TIME login record using the public utmpx(3) interface."""
import ctypes
import os
import stat


class Timeval(ctypes.Structure):
    _fields_ = [('seconds', ctypes.c_long), ('microseconds', ctypes.c_int32)]


class Utmpx(ctypes.Structure):
    # macOS SDK <utmpx.h>. getutxid returns the in-memory ABI, not the on-disk format.
    _fields_ = [('user', ctypes.c_char * 256), ('id', ctypes.c_char * 4),
                ('line', ctypes.c_char * 32), ('pid', ctypes.c_int32), ('kind', ctypes.c_short),
                ('time', Timeval), ('host', ctypes.c_char * 256), ('padding', ctypes.c_uint32 * 16)]


def boot_record():
    database = os.stat('/var/run/utmpx')
    if not stat.S_ISREG(database.st_mode) or database.st_uid != 0 or database.st_mode & 0o022:
        raise ValueError('untrusted Darwin boot record')
    libc = ctypes.CDLL(None)
    libc.getutxid.argtypes = [ctypes.POINTER(Utmpx)]
    libc.getutxid.restype = ctypes.POINTER(Utmpx)
    libc.setutxent()
    try:
        row = libc.getutxid(ctypes.byref(Utmpx(kind=2)))  # BOOT_TIME
        if not row or row.contents.kind != 2:
            raise ValueError('no Darwin BOOT_TIME record')
        stamp = row.contents.time
        if stamp.seconds <= 0 or not 0 <= stamp.microseconds < 1000000:
            raise ValueError('invalid Darwin BOOT_TIME record')
        return f'utmpx:{database.st_dev}:{database.st_ino}:{stamp.seconds}:{stamp.microseconds}'.encode()
    finally:
        libc.endutxent()
