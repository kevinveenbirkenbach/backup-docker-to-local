import tempfile
import unittest
from pathlib import Path

from baudolo import restart_state


class PendingMarkThroughALinkTest(unittest.TestCase):
    def test_a_link_at_the_mark_writes_nowhere_and_still_counts(self):
        with tempfile.TemporaryDirectory() as root:
            project = Path(root) / "wiki"
            project.mkdir()
            target = Path(root) / "elsewhere"
            mark = project / restart_state.RESTART_PENDING
            mark.symlink_to(target)
            restart_state.mark_pending(mark)
            self.assertFalse(target.exists())
            self.assertEqual(restart_state.marks_found(str(project)), [mark])


if __name__ == "__main__":
    unittest.main()
