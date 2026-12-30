from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from ft8log import Logbook
from test_logbook import SETTINGS, remote
from radio_log import contact


class QRZBridge(unittest.TestCase):
    def test_radio_save_retries_and_uploads_to_qrz_once_for_each_mode(self):
        with tempfile.TemporaryDirectory() as tmp, patch(
            "ft8log.directory", return_value=Path(tmp)
        ), patch("ft8log.load_settings", return_value=SETTINGS), patch(
            "profiles.ProfileStore.config", return_value={"Host": "test.invalid"}
        ), patch(
            "radio_log.fetch", return_value=([], 0)
        ) as fetch, patch(
            "ft8log.request", return_value={"RESULT": "OK"}
        ) as post:
            book = Logbook()
            try:
                rows = []
                for mode, dial in (("FT8", 7074000), ("FT4", 7047500)):
                    fields = {
                        k.lower(): v
                        for k, v in remote(mode=mode, FREQ=str(dial / 1e6)).items()
                    }
                    row = contact(dict(fields, file="fixture", n=len(rows) + 1))
                    rows.append(row)
                    book.radio_saved(
                        "test.invalid", "K1ABC", "W1AW", "40m", mode, dial, row["start"]
                    )

                def wait_for(condition):
                    for _ in range(160):
                        if condition():
                            return
                        time.sleep(0.025)
                    self.fail(book.status)

                wait_for(lambda: any("2 awaiting" in line for line in book.summary()))
                self.assertFalse(post.called)
                fetch.return_value = (rows, 0)
                book.wake.set()
                wait_for(lambda: any("2 sent" in line for line in book.summary()))
                self.assertEqual(post.call_count, 2)
                for req in post.call_args_list:
                    self.assertIn("logbook.qrz.com", req.args[0])
                    self.assertEqual(req.args[1]["ACTION"], "INSERT")
                    self.assertIn("W1AW", req.args[1]["ADIF"])
                self.assertEqual(
                    book.contact_sync.queue_missing("wavelog", SETTINGS), 0
                )
                before = fetch.call_count
                book.radio_saved(
                    "test.invalid", "K1ABC", "W1AW", "40m", mode, dial, row["start"]
                )
                wait_for(
                    lambda: fetch.call_count > before
                    and not any("awaiting" in line for line in book.summary())
                )
                self.assertEqual(len(book.recent()), 2)
                self.assertEqual(post.call_count, 2)
            finally:
                book.close()
