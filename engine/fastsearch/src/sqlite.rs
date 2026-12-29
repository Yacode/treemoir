// Minimal read-only SQLite3 FFI wrapper (links the system libsqlite3).
use std::ffi::{c_char, c_int, CStr, CString};

#[repr(C)]
pub struct sqlite3 {
    _private: [u8; 0],
}
#[repr(C)]
pub struct sqlite3_stmt {
    _private: [u8; 0],
}

#[link(name = "sqlite3")]
extern "C" {
    fn sqlite3_open_v2(
        filename: *const c_char,
        ppDb: *mut *mut sqlite3,
        flags: c_int,
        zVfs: *const c_char,
    ) -> c_int;
    fn sqlite3_close(db: *mut sqlite3) -> c_int;
    fn sqlite3_busy_timeout(db: *mut sqlite3, ms: c_int) -> c_int;
    fn sqlite3_errmsg(db: *mut sqlite3) -> *const c_char;
    fn sqlite3_prepare_v2(
        db: *mut sqlite3,
        zSql: *const c_char,
        nByte: c_int,
        ppStmt: *mut *mut sqlite3_stmt,
        pzTail: *mut *const c_char,
    ) -> c_int;
    fn sqlite3_step(stmt: *mut sqlite3_stmt) -> c_int;
    fn sqlite3_finalize(stmt: *mut sqlite3_stmt) -> c_int;
    fn sqlite3_column_type(stmt: *mut sqlite3_stmt, iCol: c_int) -> c_int;
    fn sqlite3_column_int64(stmt: *mut sqlite3_stmt, iCol: c_int) -> i64;
    fn sqlite3_column_text(stmt: *mut sqlite3_stmt, iCol: c_int) -> *const u8;
    fn sqlite3_column_bytes(stmt: *mut sqlite3_stmt, iCol: c_int) -> c_int;
}

const SQLITE_OK: c_int = 0;
const SQLITE_ROW: c_int = 100;
const SQLITE_DONE: c_int = 101;
const SQLITE_OPEN_READONLY: c_int = 0x0000_0001;
const SQLITE_OPEN_READWRITE: c_int = 0x0000_0002;
const SQLITE_OPEN_URI: c_int = 0x0000_0040;

pub struct Db {
    raw: *mut sqlite3,
}

unsafe impl Send for Db {}

impl Db {
    pub fn open_ro(path: &str) -> Result<Db, String> {
        let cpath = CString::new(path).map_err(|_| "invalid db path".to_string())?;
        let mut raw: *mut sqlite3 = std::ptr::null_mut();
        let rc = unsafe {
            sqlite3_open_v2(
                cpath.as_ptr(),
                &mut raw,
                SQLITE_OPEN_READONLY | SQLITE_OPEN_URI,
                std::ptr::null(),
            )
        };
        if rc != SQLITE_OK {
            let msg = if raw.is_null() {
                format!("sqlite open rc={}", rc)
            } else {
                let s = unsafe { CStr::from_ptr(sqlite3_errmsg(raw)) }
                    .to_string_lossy()
                    .into_owned();
                unsafe { sqlite3_close(raw) };
                s
            };
            return Err(format!("sqlite open failed: {}", msg));
        }
        unsafe { sqlite3_busy_timeout(raw, 5000) };
        Ok(Db { raw })
    }

    /// Open a WAL database reliably for read-only work.
    ///
    /// SQLite cannot always open a WAL DB with SQLITE_OPEN_READONLY while the
    /// watcher is checkpointing (missing/being-recreated -shm file).  Fall back
    /// to a normal read-write open with PRAGMA query_only=ON: SQLite may touch
    /// -shm, but this connection cannot modify data.
    pub fn open_readonly_stable(path: &str) -> Result<Db, String> {
        let ro = Db::open_with_flags(path, SQLITE_OPEN_READONLY)?;
        let ro_ok = match ro.prep("PRAGMA schema_version") {
            Ok(mut st) => st.step().is_ok(),
            Err(_) => false,
        };
        if ro_ok {
            return Ok(ro);
        }
        drop(ro);
        let rw = Db::open_with_flags(path, SQLITE_OPEN_READWRITE)?;
        if let Ok(mut st) = rw.prep("PRAGMA query_only=1") {
            let _ = st.step();
        }
        Ok(rw)
    }

    fn open_with_flags(path: &str, flags: c_int) -> Result<Db, String> {
        let cpath = CString::new(path).map_err(|_| "invalid db path".to_string())?;
        let mut raw: *mut sqlite3 = std::ptr::null_mut();
        let rc = unsafe { sqlite3_open_v2(cpath.as_ptr(), &mut raw, flags | SQLITE_OPEN_URI, std::ptr::null()) };
        if rc != SQLITE_OK {
            let msg = if raw.is_null() {
                format!("sqlite open rc={}", rc)
            } else {
                let s = unsafe { CStr::from_ptr(sqlite3_errmsg(raw)) }.to_string_lossy().into_owned();
                unsafe { sqlite3_close(raw) };
                s
            };
            return Err(format!("sqlite open failed: {}", msg));
        }
        unsafe { sqlite3_busy_timeout(raw, 5000) };
        Ok(Db { raw })
    }

    pub fn prep(&self, sql: &str) -> Result<Stmt, String> {
        let csql = CString::new(sql).map_err(|_| "sql contains NUL".to_string())?;
        let mut stmt: *mut sqlite3_stmt = std::ptr::null_mut();
        let rc = unsafe {
            sqlite3_prepare_v2(self.raw, csql.as_ptr(), -1, &mut stmt, std::ptr::null_mut())
        };
        if rc != SQLITE_OK {
            let msg = unsafe { CStr::from_ptr(sqlite3_errmsg(self.raw)) }
                .to_string_lossy()
                .into_owned();
            return Err(format!("sqlite prepare failed: {} [{}]", msg, sql));
        }
        Ok(Stmt { raw: stmt, db: self.raw })
    }
}

impl Drop for Db {
    fn drop(&mut self) {
        if !self.raw.is_null() {
            unsafe { sqlite3_close(self.raw) };
        }
    }
}

pub struct Stmt {
    raw: *mut sqlite3_stmt,
    db: *mut sqlite3,
}
unsafe impl Send for Stmt {}

impl Stmt {
    pub fn step(&mut self) -> Result<bool, String> {
        let rc = unsafe { sqlite3_step(self.raw) };
        if rc == SQLITE_ROW {
            Ok(true)
        } else if rc == SQLITE_DONE {
            Ok(false)
        } else {
            let msg = unsafe { CStr::from_ptr(sqlite3_errmsg(self.db)) }
                .to_string_lossy()
                .into_owned();
            Err(format!("sqlite step failed (rc={}): {}", rc, msg))
        }
    }

    pub fn is_null(&self, i: usize) -> bool {
        unsafe { sqlite3_column_type(self.raw, i as c_int) == 5 }
    }

    pub fn i64(&self, i: usize) -> i64 {
        unsafe { sqlite3_column_int64(self.raw, i as c_int) }
    }

    pub fn i32(&self, i: usize) -> i32 {
        unsafe { sqlite3_column_int64(self.raw, i as c_int) as i32 }
    }

    pub fn text(&self, i: usize) -> String {
        unsafe {
            if sqlite3_column_type(self.raw, i as c_int) == 5 {
                return String::new();
            }
            let ptr = sqlite3_column_text(self.raw, i as c_int);
            let len = sqlite3_column_bytes(self.raw, i as c_int);
            if ptr.is_null() || len <= 0 {
                return String::new();
            }
            let bytes = std::slice::from_raw_parts(ptr, len as usize);
            String::from_utf8_lossy(bytes).into_owned()
        }
    }

    pub fn opt_i32(&self, i: usize) -> Option<i32> {
        if unsafe { sqlite3_column_type(self.raw, i as c_int) == 5 } {
            None
        } else {
            Some(unsafe { sqlite3_column_int64(self.raw, i as c_int) as i32 })
        }
    }
}

impl Drop for Stmt {
    fn drop(&mut self) {
        if !self.raw.is_null() {
            unsafe { sqlite3_finalize(self.raw) };
            self.raw = std::ptr::null_mut();
        }
    }
}
