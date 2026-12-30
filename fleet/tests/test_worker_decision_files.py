"""Owner approval decision files of the Linux worker, checked on their own.

The worker waits for a local owner decision before it calls the local model (`inference.run`) or starts an
allowlisted development job (`dev.run`). The decision is a tiny file under the worker state directory. These tests
pin what the helpers `write_*_decision` and `read_*_decision` accept and refuse, with no coordinator, no network
and no model. They do not start a worker; the end-to-end gates are in `test_linux_worker.py` and
`test_linux_worker_dev_jobs.py`. Files are made in a temporary directory owned by the test user.
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from victorfleet import linux_worker as lw

KINDS = (
    ("inference", lw.write_inference_decision, lw.read_inference_decision, lw.inference_decision_path, lw.INFERENCE_APPROVAL_DIR),
    ("development", lw.write_dev_decision, lw.read_dev_decision, lw.dev_decision_path, lw.DEV_APPROVAL_DIR),
)


class DecisionFileTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.state = Path(self._tmp.name) / "state"
        self.state.mkdir(mode=0o700)

    def each(self):
        for kind in KINDS:
            with self.subTest(kind=kind[0]):
                yield kind

    def test_a_decision_round_trips_and_the_files_are_private(self):
        for _, write, read, path_of, dirname in self.each():
            self.assertIsNone(read(self.state, "job-1.run", 1))
            path = write(self.state, "job-1.run", 1, "approved")
            self.assertEqual(path, path_of(self.state, "job-1.run", 1))
            self.assertEqual(read(self.state, "job-1.run", 1), "approved")
            self.assertEqual(oct(path.stat().st_mode & 0o777), "0o600")
            self.assertEqual(oct((self.state / dirname).stat().st_mode & 0o777), "0o700")

    def test_a_later_decision_replaces_an_earlier_one_for_the_same_attempt_only(self):
        for _, write, read, _, _ in self.each():
            write(self.state, "job-2.run", 1, "approved")
            write(self.state, "job-2.run", 2, "approved")
            write(self.state, "job-2.run", 1, "denied")
            self.assertEqual(read(self.state, "job-2.run", 1), "denied")
            self.assertEqual(read(self.state, "job-2.run", 2), "approved")
            self.assertIsNone(read(self.state, "job-3.run", 1))

    def test_an_inference_decision_never_approves_a_development_job_or_the_reverse(self):
        lw.write_inference_decision(self.state, "job-4.run", 1, "approved")
        self.assertIsNone(lw.read_dev_decision(self.state, "job-4.run", 1))
        lw.write_dev_decision(self.state, "job-5.run", 1, "approved")
        self.assertIsNone(lw.read_inference_decision(self.state, "job-5.run", 1))

    def test_only_approved_or_denied_can_be_written(self):
        for _, write, read, _, _ in self.each():
            for bad in ("", "yes", "APPROVED", "approved\n", None, True):
                with self.assertRaises(lw.WorkerError):
                    write(self.state, "job-6.run", 1, bad)
            self.assertIsNone(read(self.state, "job-6.run", 1))

    def test_bad_job_ids_and_attempt_numbers_are_refused_before_any_file_is_touched(self):
        for _, write, read, _, dirname in self.each():
            for job in ("", "a/b", "../x", "a b", "x" * 97, None, 7, b"job"):
                with self.assertRaises(lw.WorkerError, msg=repr(job)):
                    write(self.state, job, 1, "approved")
                with self.assertRaises(lw.WorkerError, msg=repr(job)):
                    read(self.state, job, 1)
            for n in (0, 6, -1, "1", 1.0, True, None):
                with self.assertRaises(lw.WorkerError, msg=repr(n)):
                    write(self.state, "job-7.run", n, "approved")
                with self.assertRaises(lw.WorkerError, msg=repr(n)):
                    read(self.state, "job-7.run", n)
            self.assertEqual(sorted(p.name for p in (self.state / dirname).iterdir()), [])

    def test_a_file_that_others_can_read_or_write_is_refused(self):
        for _, write, read, _, _ in self.each():
            path = write(self.state, "job-8.run", 1, "approved")
            for mode in (0o640, 0o604, 0o660, 0o666, 0o644):
                os.chmod(path, mode)
                with self.assertRaises(lw.WorkerError, msg=oct(mode)):
                    read(self.state, "job-8.run", 1)
            os.chmod(path, 0o400)
            self.assertEqual(read(self.state, "job-8.run", 1), "approved")

    def test_a_symlink_in_place_of_the_file_is_refused_and_never_followed_when_writing(self):
        for _, write, read, path_of, _ in self.each():
            real = Path(self._tmp.name) / ("real-" + path_of(self.state, "job-9.run", 1).parent.name)
            real.write_text("approved\n")
            os.chmod(real, 0o600)
            write(self.state, "job-10.run", 1, "denied")  # creates the directory
            link = path_of(self.state, "job-9.run", 1)
            link.symlink_to(real)
            with self.assertRaises(lw.WorkerError):
                read(self.state, "job-9.run", 1)
            with self.assertRaises(lw.WorkerError):
                write(self.state, "job-9.run", 1, "denied")
            self.assertEqual(real.read_text(), "approved\n")

    def test_a_second_hard_link_to_the_file_is_refused(self):
        for _, write, read, path_of, _ in self.each():
            path = write(self.state, "job-11.run", 1, "approved")
            other = Path(self._tmp.name) / ("hard-" + path.parent.name)
            os.link(path, other)
            with self.assertRaises(lw.WorkerError):
                read(self.state, "job-11.run", 1)
            other.unlink()
            self.assertEqual(read(self.state, "job-11.run", 1), "approved")

    def test_a_directory_in_place_of_the_file_is_refused(self):
        for _, write, read, path_of, _ in self.each():
            write(self.state, "job-12.run", 1, "denied")
            path_of(self.state, "job-13.run", 1).mkdir(mode=0o700)
            with self.assertRaises(lw.WorkerError):
                read(self.state, "job-13.run", 1)

    def test_unreadable_content_is_refused_rather_than_guessed(self):
        for _, write, read, path_of, _ in self.each():
            path = write(self.state, "job-14.run", 1, "approved")
            for raw in (b"", b"maybe\n", b"APPROVED\n", b"approved denied\n", "apprové\n".encode(), b"\xff\xfe", b"x" * 100):
                path.write_bytes(raw)
                os.chmod(path, 0o600)
                with self.assertRaises(lw.WorkerError, msg=repr(raw)):
                    read(self.state, "job-14.run", 1)
            for raw in (b"approved", b"approved\n", b"  denied \n"):
                path.write_bytes(raw)
                os.chmod(path, 0o600)
                self.assertIn(read(self.state, "job-14.run", 1), ("approved", "denied"))

    def test_a_decision_directory_that_is_not_private_or_is_a_link_is_refused(self):
        for _, write, read, path_of, dirname in self.each():
            folder = self.state / dirname
            folder.mkdir(mode=0o755)
            os.chmod(folder, 0o755)
            with self.assertRaises(lw.WorkerError):
                write(self.state, "job-15.run", 1, "approved")
            self.assertEqual(list(folder.iterdir()), [])
            folder.rmdir()
            target = Path(self._tmp.name) / ("elsewhere-" + dirname)
            target.mkdir(mode=0o700)
            folder.symlink_to(target, target_is_directory=True)
            with self.assertRaises(lw.WorkerError):
                write(self.state, "job-15.run", 1, "approved")
            self.assertEqual(list(target.iterdir()), [])
            folder.unlink()


if __name__ == "__main__":
    unittest.main()
