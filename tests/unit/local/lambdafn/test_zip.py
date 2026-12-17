import os
import platform
import shutil
import stat
import zipfile
from contextlib import contextmanager
from tempfile import NamedTemporaryFile, mkdtemp
from unittest import TestCase
from unittest import skipIf
from unittest.mock import patch
from parameterized import parameterized, param

from samcli.local.lambdafn.zip import unzip, _override_permissions

# On Windows, permissions do not match 1:1 with permissions on Unix systems.
SKIP_UNZIP_PERMISSION_TESTS = platform.system() == "Windows"


@skipIf(SKIP_UNZIP_PERMISSION_TESTS, "Skip UnZip Permissions tests in Windows only")
class TestUnzipWithPermissions(TestCase):
    """
    External Attribute Magic = type + permission + DOS is-dir flag?

    TTTTugsrwxrwxrwx0000000000ADVSHR
    ^^^^____________________________ File Type [UPPER 4 bits, 29-32]
        ^___________________________ setuid [bit 28]
         ^__________________________ setgid [bit 27]
          ^_________________________ sticky [bit 26]
           ^^^^^^^^^________________ Permissions [bits 17-25]
                    ^^^^^^^^________ Other [bits 9-16]
                            ^^^^^^^^ DOS attribute bits: [LOWER 8 bits]

    Interesting File Types
    S_IFDIR  0040000  /* directory */
    S_IFREG  0100000  /* regular */
    S_IFLNK  0120000  /* symbolic link */

    See: https://unix.stackexchange.com/questions/14705/%20the-zip-formats-external-file-attribute
    """

    files_with_external_attr = {
        "1.txt": {"file_type": 0o10, "contents": b"foo", "permissions": 0o644},
        "folder1/2.txt": {"file_type": 0o10, "contents": b"bar", "permissions": 0o777},
        "folder2/subdir/3.txt": {"file_type": 0o10, "contents": b"foo bar", "permissions": 0o666},
        "folder2/subdir/4.txt": {"file_type": 0o10, "contents": b"bar foo", "permissions": 0o400},
        "symlinkToF2": {"file_type": 0o12, "contents": b"1.txt", "permissions": 0o644},
    }

    expected_files = 0
    expected_symlinks = 0
    actual_files = 0
    actual_symlinks = 0

    @parameterized.expand([param(True), param(False)])
    def test_must_unzip(self, verify_external_attributes):
        self._reset(verify_external_attributes)

        with self._create_zip(self.files_with_external_attr, verify_external_attributes) as zip_file_name:
            with self._temp_dir() as extract_dir:
                unzip(zip_file_name, extract_dir)

                for root, dirs, files in os.walk(extract_dir):
                    for file in files:
                        self._verify_file(extract_dir, file, root, verify_external_attributes)

        self._verify_file_count(verify_external_attributes)

    def test_must_block_absolute_symlink_by_default(self):
        """Test that absolute symlinks are blocked when mount_symlinks=False"""
        files_with_absolute_symlink = {
            "1.txt": {"file_type": 0o10, "contents": b"foo", "permissions": 0o644},
            "absolute_link": {"file_type": 0o12, "contents": b"/tmp/external", "permissions": 0o644},
        }

        with self._create_zip(files_with_absolute_symlink) as zip_file_name:
            with self._temp_dir() as extract_dir:
                with self.assertRaises(ValueError) as context:
                    unzip(zip_file_name, extract_dir, mount_symlinks=False)

                self.assertIn("absolute target", str(context.exception).lower())

    def test_must_block_relative_escape_symlink_by_default(self):
        """Test that relative symlinks escaping the directory are blocked when mount_symlinks=False"""
        files_with_escape_symlink = {
            "1.txt": {"file_type": 0o10, "contents": b"foo", "permissions": 0o644},
            "escape_link": {"file_type": 0o12, "contents": b"../../external", "permissions": 0o644},
        }

        with self._create_zip(files_with_escape_symlink) as zip_file_name:
            with self._temp_dir() as extract_dir:
                with self.assertRaises(ValueError) as context:
                    unzip(zip_file_name, extract_dir, mount_symlinks=False)

                self.assertIn("outside", str(context.exception).lower())

    def test_must_allow_regular_symlink_by_default(self):
        """Test that symlinks within the extraction directory are allowed by default"""
        with self._create_zip(self.files_with_external_attr) as zip_file_name:
            with self._temp_dir() as extract_dir:
                unzip(zip_file_name, extract_dir, mount_symlinks=False)

                # Verify that symlink was created
                regular_path = os.path.join(extract_dir, "symlinkToF2")
                self.assertTrue(os.path.islink(regular_path))
                self.assertEqual(os.readlink(regular_path), "1.txt")

    def test_must_block_subdirectory_symlink_escaping_extraction_dir(self):
        """Test that a symlink nested in a subdirectory escaping via relative path is blocked"""
        files_with_nested_escape = {
            "1.txt": {"file_type": 0o10, "contents": b"foo", "permissions": 0o644},
            "subdir/link": {"file_type": 0o12, "contents": b"../../../external", "permissions": 0o644},
        }

        with self._create_zip(files_with_nested_escape) as zip_file_name:
            with self._temp_dir() as extract_dir:
                with self.assertRaises(ValueError) as context:
                    unzip(zip_file_name, extract_dir, mount_symlinks=False)

                self.assertIn("outside", str(context.exception).lower())

    def test_must_allow_relative_escape_symlink_with_mount_symlinks(self):
        """Test that relative symlinks escaping the directory are allowed when mount_symlinks=True"""
        files_with_escape_symlink = {
            "1.txt": {"file_type": 0o10, "contents": b"foo", "permissions": 0o644},
            "escape_link": {"file_type": 0o12, "contents": b"../../external", "permissions": 0o644},
        }

        with self._create_zip(files_with_escape_symlink) as zip_file_name:
            with self._temp_dir() as extract_dir:
                unzip(zip_file_name, extract_dir, mount_symlinks=True)

                link_path = os.path.join(extract_dir, "escape_link")
                self.assertTrue(os.path.islink(link_path))
                self.assertEqual(os.readlink(link_path), "../../external")

    def test_must_allow_absolute_symlink_with_mount_symlinks(self):
        """Test that absolute symlinks are allowed when mount_symlinks=True"""
        files_with_absolute_symlink = {
            "1.txt": {"file_type": 0o10, "contents": b"foo", "permissions": 0o644},
            "external_link": {"file_type": 0o12, "contents": b"/tmp/external", "permissions": 0o644},
        }

        with self._create_zip(files_with_absolute_symlink) as zip_file_name:
            with self._temp_dir() as extract_dir:
                unzip(zip_file_name, extract_dir, mount_symlinks=True)

                # Verify the symlink was created
                link_path = os.path.join(extract_dir, "external_link")
                self.assertTrue(os.path.islink(link_path))
                self.assertEqual(os.readlink(link_path), "/tmp/external")

    @contextmanager
    def _reset(self, verify_external_attributes):
        self.expected_files = 0
        self.expected_symlinks = 0
        self.actual_files = 0
        self.actual_symlinks = 0
        if verify_external_attributes:
            for filename, data in self.files_with_external_attr.items():
                if data["file_type"] == 0o12:
                    self.expected_symlinks += 1
                elif data["file_type"] == 0o10:
                    self.expected_files += 1

    @contextmanager
    def _create_zip(self, file_dict, add_attributes=True):
        zipfilename = None
        try:
            zipfilename = NamedTemporaryFile(mode="w+b").name

            zf = zipfile.ZipFile(zipfilename, "w", zipfile.ZIP_DEFLATED)
            for filename, data in file_dict.items():
                fileinfo = zipfile.ZipInfo(filename)

                if add_attributes:
                    fileinfo.external_attr = (data["file_type"] << 28) | (data["permissions"] << 16)

                zf.writestr(fileinfo, data["contents"])

            zf.close()

            yield zipfilename

        finally:
            if zipfilename:
                os.remove(zipfilename)

    @contextmanager
    def _verify_file(self, extract_dir, file, root, verify_external_attributes):
        filepath = os.path.join(extract_dir, root, file)
        key = os.path.relpath(filepath, extract_dir)
        mode = os.lstat(filepath).st_mode
        actual_permissions = oct(stat.S_IMODE(mode))
        expected_permission = oct(self.files_with_external_attr[key]["permissions"])

        self.assertIn(key, self.files_with_external_attr)
        if verify_external_attributes:
            self._verify_external_attributes(actual_permissions, expected_permission, key, mode)

    @contextmanager
    def _verify_external_attributes(self, actual_permissions, expected_permission, key, mode):
        if stat.S_ISREG(mode):
            self.assertTrue(self.files_with_external_attr[key]["file_type"] == 0o10, "Expected a regular file.")
            self.actual_files += 1
        elif stat.S_ISLNK(mode):
            self.assertTrue(self.files_with_external_attr[key]["file_type"] == 0o12, "Expected a Symlink.")
            self.actual_symlinks += 1
            return

        self.assertEqual(
            expected_permission,
            actual_permissions,
            "File {} has wrong permission {}, expected {}.".format(key, actual_permissions, expected_permission),
        )

    @contextmanager
    def _verify_file_count(self, verify_external_attributes):
        if verify_external_attributes:
            self.assertEqual(
                self.expected_files,
                self.actual_files,
                "Expected {} files but found {}.".format(self.expected_files, self.actual_files),
            )
            self.assertEqual(
                self.expected_symlinks,
                self.actual_symlinks,
                "Expected {} symlinks but found {}.".format(self.expected_symlinks, self.actual_symlinks),
            )

    @contextmanager
    def _temp_dir(self):
        name = None
        try:
            name = mkdtemp()
            yield name
        finally:
            if name:
                shutil.rmtree(name)


class TestOverridePermissions(TestCase):
    @patch("samcli.local.lambdafn.zip.os")
    def test_must_override_permissions(self, os_patch):
        _override_permissions(path="./home", permission=0o700)

        os_patch.chmod.assert_called_once_with("./home", 0o700)

    @patch("samcli.local.lambdafn.zip.os")
    def test_must_not_override_permissions(self, os_patch):
        _override_permissions(path="./home", permission=None)

        os_patch.chmod.assert_not_called()


class TestUnzipPathCollisions(TestCase):
    """
    Archives built with some Java build tools contain both a directory entry
    ("LICENSE/") and a file entry ("LICENSE") for the same path. The file entry
    must survive instead of being silently dropped (issue #6263).
    """

    LICENSE_TEXT = "Apache License, Version 2.0"

    @contextmanager
    def zip_dir_then_file(self):
        name = mkdtemp()
        try:
            zip_path = os.path.join(name, "app.jar")
            with zipfile.ZipFile(zip_path, "w") as z:
                z.writestr(zipfile.ZipInfo("LICENSE/"), "")
                z.writestr("LICENSE", self.LICENSE_TEXT)
            yield zip_path
        finally:
            shutil.rmtree(name)

    @contextmanager
    def zip_file_then_dir(self):
        name = mkdtemp()
        try:
            zip_path = os.path.join(name, "app.jar")
            with zipfile.ZipFile(zip_path, "w") as z:
                z.writestr("LICENSE", self.LICENSE_TEXT)
                z.writestr(zipfile.ZipInfo("LICENSE/"), "")
            yield zip_path
        finally:
            shutil.rmtree(name)

    def test_unzip_extracts_file_entry_colliding_with_directory_entry(self):
        with self.zip_dir_then_file() as zip_path:
            output_dir = mkdtemp()
            try:
                unzip(zip_path, output_dir)

                license_path = os.path.join(output_dir, "LICENSE")
                self.assertTrue(os.path.isfile(license_path))
                self.assertEqual(open(license_path).read(), self.LICENSE_TEXT)
            finally:
                shutil.rmtree(output_dir)

    def test_unzip_keeps_file_entry_colliding_with_later_directory_entry(self):
        with self.zip_file_then_dir() as zip_path:
            output_dir = mkdtemp()
            try:
                unzip(zip_path, output_dir)

                license_path = os.path.join(output_dir, "LICENSE")
                self.assertTrue(os.path.isfile(license_path))
                self.assertEqual(open(license_path).read(), self.LICENSE_TEXT)
            finally:
                shutil.rmtree(output_dir)

    def test_unzip_skips_file_entry_colliding_with_non_empty_directory(self):
        # A pre-existing non-empty directory must never be removed to make room
        # for a file entry with the same name.
        name = mkdtemp()
        try:
            zip_path = os.path.join(name, "app.jar")
            with zipfile.ZipFile(zip_path, "w") as z:
                # only a file entry, to isolate the collision handling
                z.writestr("LICENSE", self.LICENSE_TEXT)
                # also exercise the directory entry with realistic permissions,
                # like the ones emitted by Java build tools
                dir_info = zipfile.ZipInfo("LICENSE/")
                dir_info.external_attr = 0o40755 << 16
                z.writestr(dir_info, "")

            output_dir = mkdtemp()
            try:
                colliding_dir = os.path.join(output_dir, "LICENSE")
                os.makedirs(colliding_dir)
                existing_file = os.path.join(colliding_dir, "notices.txt")
                with open(existing_file, "w") as fd:
                    fd.write("do not lose me")

                unzip(zip_path, output_dir)

                self.assertTrue(os.path.isdir(colliding_dir))
                self.assertTrue(os.path.isfile(existing_file))
                self.assertEqual(open(existing_file).read(), "do not lose me")
            finally:
                shutil.rmtree(output_dir)
        finally:
            shutil.rmtree(name)
