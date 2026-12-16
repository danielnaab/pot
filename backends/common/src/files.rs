//! The run folder's files, never through a link (audit F9): what every Rust backend writes, reads and removes there.

use std::fs;
use std::os::unix::fs::PermissionsExt;
use std::path::Path;

/// An error that names its path.
pub fn at(path: &Path) -> impl Fn(std::io::Error) -> std::io::Error + '_ {
    move |e| std::io::Error::new(e.kind(), format!("{}: {e}", path.display()))
}

/// Write PATH afresh: whatever is there is removed first (a file pot left read-only, or a link someone planted),
/// then a new file is created exclusively, which never follows a link (audit F9).
///
/// # Errors
///
/// The I/O error, naming PATH.
pub fn write_new(path: &Path, bytes: &[u8], mode: u32) -> std::io::Result<()> {
    use std::io::Write as _;
    use std::os::unix::fs::OpenOptionsExt;
    match path.symlink_metadata() {
        Ok(m) if m.is_dir() => {
            return Err(std::io::Error::new(
                std::io::ErrorKind::AlreadyExists,
                "a folder is in the way",
            ))
            .map_err(at(path));
        }
        Ok(_) => fs::remove_file(path).map_err(at(path))?,
        Err(_) => {}
    }
    let mut f = fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .mode(mode)
        .open(path)
        .map_err(at(path))?;
    f.write_all(bytes).map_err(at(path))?;
    fs::set_permissions(path, fs::Permissions::from_mode(mode)).map_err(at(path))
}

/// Write PATH whole or not at all: `PATH.new` written afresh ([`write_new`]) and synced, then renamed over PATH (a
/// link there is replaced, never followed), and the folder synced. A process killed at any moment leaves PATH as it
/// was or whole, never empty or part written; at most a `PATH.new`, which the next write replaces.
///
/// # Errors
///
/// The I/O error, naming PATH (or `PATH.new`); `PATH.new` is removed then.
pub fn write_whole(path: &Path, bytes: &[u8], mode: u32) -> std::io::Result<()> {
    let mut name = path.file_name().unwrap_or_default().to_os_string();
    name.push(".new");
    let new = path.with_file_name(name);
    let done = write_new(&new, bytes, mode)
        .and_then(|()| fs::File::open(&new).and_then(|f| f.sync_all()).map_err(at(&new)))
        .and_then(|()| fs::rename(&new, path).map_err(at(path)));
    if let Err(e) = done {
        if new.symlink_metadata().is_ok_and(|m| m.is_file()) {
            let _ = fs::remove_file(&new);
        }
        return Err(e);
    }
    let dir = path
        .parent()
        .filter(|d| !d.as_os_str().is_empty())
        .unwrap_or(Path::new("."));
    fs::File::open(dir).and_then(|d| d.sync_all()).map_err(at(dir))
}

/// A folder of the run's: created, or kept when it is a real folder; a link there is refused.
///
/// # Errors
///
/// The I/O error, naming PATH.
pub fn dir_new(path: &Path) -> std::io::Result<()> {
    match path.symlink_metadata() {
        Ok(m) if m.is_dir() => Ok(()),
        Ok(_) => Err(std::io::Error::new(
            std::io::ErrorKind::AlreadyExists,
            "not a folder",
        ))
        .map_err(at(path)),
        Err(_) => fs::create_dir(path).map_err(at(path)),
    }
}

/// A file of the run's, read only when it is a regular file: never through a link planted in the run folder.
///
/// # Errors
///
/// The I/O error, naming PATH.
pub fn read_own(path: &Path) -> std::io::Result<Vec<u8>> {
    let m = path.symlink_metadata().map_err(at(path))?;
    if !m.file_type().is_file() {
        return Err(std::io::Error::new(
            std::io::ErrorKind::InvalidData,
            "not a regular file",
        ))
        .map_err(at(path));
    }
    fs::read(path).map_err(at(path))
}

/// At most MAX bytes of a file of the run's, as [`read_own`] reads it, and whether there was more.
///
/// # Errors
///
/// The I/O error, naming PATH.
pub fn read_own_head(path: &Path, max: u64) -> std::io::Result<(Vec<u8>, bool)> {
    use std::io::Read as _;
    let m = path.symlink_metadata().map_err(at(path))?;
    if !m.file_type().is_file() {
        return Err(std::io::Error::new(
            std::io::ErrorKind::InvalidData,
            "not a regular file",
        ))
        .map_err(at(path));
    }
    let mut b = vec![];
    fs::File::open(path)
        .map_err(at(path))?
        .take(max.saturating_add(1))
        .read_to_end(&mut b)
        .map_err(at(path))?;
    let more = b.len() as u64 > max;
    b.truncate(usize::try_from(max).unwrap_or(usize::MAX).min(b.len()));
    Ok((b, more))
}

/// Remove PATH: a folder with what is in it, or a file or link (never followed). Missing is done.
///
/// # Errors
///
/// The I/O error of the removal.
pub fn remove_tree(path: &Path) -> std::io::Result<()> {
    match path.symlink_metadata() {
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(()),
        Err(e) => Err(e),
        Ok(m) if m.is_dir() => fs::remove_dir_all(path),
        Ok(_) => fs::remove_file(path),
    }
}

/// PATH is a real folder (not a link to one).
#[must_use]
pub fn is_real_dir(p: &Path) -> bool {
    p.symlink_metadata().is_ok_and(|m| m.is_dir())
}

/// PATH is a regular file (not a link to one).
#[must_use]
pub fn is_own_file(p: &Path) -> bool {
    p.symlink_metadata().is_ok_and(|m| m.file_type().is_file())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn dir(name: &str) -> std::path::PathBuf {
        let d = std::env::temp_dir().join(format!("pot-backend-files-{name}-{}", std::process::id()));
        let _ = remove_tree(&d);
        fs::create_dir(&d).unwrap();
        d
    }

    /// F9: a link planted where the run writes is replaced, never written through; a folder there is refused.
    #[test]
    fn write_new_never_writes_through_a_link() {
        let d = dir("write");
        let target = d.join("target");
        fs::write(&target, "kept").unwrap();
        std::os::unix::fs::symlink(&target, d.join("f")).unwrap();
        write_new(&d.join("f"), b"new", 0o600).unwrap();
        assert_eq!(fs::read(&target).unwrap(), b"kept");
        assert_eq!(fs::read(d.join("f")).unwrap(), b"new");
        assert!(!d.join("f").symlink_metadata().unwrap().file_type().is_symlink());
        fs::create_dir(d.join("sub")).unwrap();
        assert!(write_new(&d.join("sub"), b"x", 0o600).is_err());
        remove_tree(&d).unwrap();
    }

    /// msb network review 3, finding 4: a record is written whole or not at all: through a `.new` file renamed over it
    /// (a link there replaced, never followed), none left behind; a folder in the way is an error, and the `.new` goes.
    #[test]
    fn write_whole_replaces_at_once() {
        let d = dir("whole");
        let target = d.join("target");
        fs::write(&target, "kept").unwrap();
        std::os::unix::fs::symlink(&target, d.join("rec")).unwrap();
        // a stale `.new` (a writer killed before its rename) is replaced
        fs::write(d.join("rec.new"), "stale").unwrap();
        write_whole(&d.join("rec"), b"1 2 3\n", 0o600).unwrap();
        assert_eq!(fs::read(&target).unwrap(), b"kept");
        assert_eq!(fs::read(d.join("rec")).unwrap(), b"1 2 3\n");
        let m = d.join("rec").symlink_metadata().unwrap();
        assert!(m.is_file() && m.permissions().mode() & 0o777 == 0o600);
        assert!(!d.join("rec.new").exists());
        fs::create_dir(d.join("sub")).unwrap();
        let e = write_whole(&d.join("sub"), b"x", 0o600).unwrap_err();
        assert!(e.to_string().contains("sub"), "{e}");
        assert!(!d.join("sub.new").exists() && d.join("sub").is_dir());
        remove_tree(&d).unwrap();
    }

    /// `read_own` refuses a link; `remove_tree` removes a link, never what it names; `dir_new` refuses a link.
    #[test]
    fn links_are_never_followed() {
        let d = dir("links");
        let other = d.join("other");
        fs::create_dir(&other).unwrap();
        fs::write(other.join("keep"), "x").unwrap();
        std::os::unix::fs::symlink(&other, d.join("ln")).unwrap();
        std::os::unix::fs::symlink(other.join("keep"), d.join("fl")).unwrap();
        assert!(read_own(&d.join("fl")).is_err());
        assert!(dir_new(&d.join("ln")).is_err());
        assert!(!is_real_dir(&d.join("ln")) && !is_own_file(&d.join("fl")));
        remove_tree(&d.join("ln")).unwrap();
        assert!(other.join("keep").exists());
        remove_tree(&d.join("missing")).unwrap();
        remove_tree(&d).unwrap();
        assert!(!d.exists());
    }
}
