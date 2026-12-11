#!/usr/bin/env python3
from __future__ import annotations

import argparse
import os
import shutil
import tarfile
import tempfile
from pathlib import Path, PurePosixPath

ALLOWED_ROOTS = frozenset({"config", "work"})


def _within(root: Path, candidate: Path) -> bool:
    try:
        candidate.relative_to(root)
    except ValueError:
        return False
    return True


def _validate_member(root: Path, member: tarfile.TarInfo) -> None:
    path = PurePosixPath(member.name)
    if path.is_absolute() or not path.parts or path.parts[0] not in ALLOWED_ROOTS:
        raise ValueError("state archive contains an invalid path")
    if ".." in path.parts or member.isdev() or member.isfifo() or member.islnk():
        raise ValueError("state archive contains an unsafe entry")
    destination = (root / Path(*path.parts)).resolve(strict=False)
    if not _within(root, destination):
        raise ValueError("state archive path escapes the state root")
    if member.issym():
        link = PurePosixPath(member.linkname)
        if link.is_absolute():
            raise ValueError("state archive contains an absolute symlink")
        target = (destination.parent / Path(*link.parts)).resolve(strict=False)
        if not _within(root, target):
            raise ValueError("state archive symlink escapes the state root")


def _extract_safely(bundle: tarfile.TarFile, members: list[tarfile.TarInfo], root: Path) -> None:
    directories: list[tuple[Path, int]] = []
    symlinks: list[tuple[Path, str]] = []
    seen: set[PurePosixPath] = set()
    for member in members:
        relative = PurePosixPath(member.name)
        if relative in seen:
            raise ValueError("state archive contains duplicate paths")
        seen.add(relative)
        target = root / Path(*relative.parts)
        if member.isdir():
            target.mkdir(parents=True, exist_ok=True)
            directories.append((target, member.mode & 0o777))
        elif member.isfile():
            target.parent.mkdir(parents=True, exist_ok=True)
            source = bundle.extractfile(member)
            if source is None:
                raise ValueError("state archive file has no payload")
            descriptor = os.open(
                target,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
                member.mode & 0o777,
            )
            with source, os.fdopen(descriptor, "wb") as output:
                shutil.copyfileobj(source, output)
            os.chmod(target, member.mode & 0o777)
        elif member.issym():
            target.parent.mkdir(parents=True, exist_ok=True)
            symlinks.append((target, member.linkname))
        else:
            raise ValueError("state archive contains an unsupported entry")

    for target, linkname in symlinks:
        os.symlink(linkname, target)
    for target, mode in reversed(directories):
        os.chmod(target, mode)


def restore(archive: Path, destination: Path) -> None:
    destination.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".acme-restore-", dir=destination)).resolve()
    try:
        with tarfile.open(archive, "r:gz") as bundle:
            members = bundle.getmembers()
            for member in members:
                _validate_member(staging, member)
            _extract_safely(bundle, members, staging)
        for child_name in ALLOWED_ROOTS:
            child = destination / child_name
            if child.is_symlink() or child.is_file():
                child.unlink()
            elif child.exists():
                shutil.rmtree(child)
            restored_child = staging / child_name
            if restored_child.exists():
                os.replace(restored_child, child)
            else:
                child.mkdir(parents=True)
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def pack(source: Path, archive: Path) -> None:
    source = source.resolve()
    archive.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive, "w:gz") as bundle:
        for child_name in sorted(ALLOWED_ROOTS):
            child = source / child_name
            if child.exists():
                bundle.add(child, arcname=child_name, recursive=True)
    os.chmod(archive, 0o600)


def main() -> None:
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command", required=True)
    restore_parser = subparsers.add_parser("restore")
    restore_parser.add_argument("archive", type=Path)
    restore_parser.add_argument("destination", type=Path)
    pack_parser = subparsers.add_parser("pack")
    pack_parser.add_argument("source", type=Path)
    pack_parser.add_argument("archive", type=Path)
    args = parser.parse_args()
    if args.command == "restore":
        restore(args.archive, args.destination)
    else:
        pack(args.source, args.archive)


if __name__ == "__main__":
    main()
