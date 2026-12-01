import io
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from workspace_gc import cli, report, inventory, empties, husks
from tests.helpers import ok_signals


class TestReportPublication(unittest.TestCase):
    def test_receipt_requires_synced_report_pair(self):
        for fault in (None, "write", "file sync", "first replace", "first replace after rename",
                      "second replace", "directory sync"):
            with self.subTest(fault=fault), tempfile.TemporaryDirectory() as tmp:
                self.check_publication(Path(tmp), fault)

    def test_staged_file_cleanup_failure_preserves_publication_diagnostic(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.check_publication(Path(tmp), "file sync", fail_unlink=True)

    def test_short_write_in_either_stage_preserves_both_reports(self):
        for name in ("latest.json", "latest.txt"):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as tmp:
                self.check_publication(Path(tmp), f"short write while staging {name}")

    def check_publication(self, out_dir, fault, *, fail_unlink=False):
        txt, data = out_dir / "latest.txt", out_dir / "latest.json"
        txt.write_text("prior text evidence")
        data.write_text("prior JSON evidence")
        inv = inventory.Inventory(roots=["/synthetic"], checkouts=[], signals=ok_signals())
        inv.run = inventory.Run(skipped=1, prune_errors={"/synthetic/λ": "synthetic prune failure"})
        args = cli.parser().parse_args(["report", "--apply", "--out-dir", str(out_dir),
                                       "--work-item", "synthetic"])
        events = []
        real_sync, real_replace = os.fsync, os.replace
        real_fdopen = os.fdopen
        real_unlink = os.unlink

        def fdopen(fd, *args, **kwargs):
            fh = real_fdopen(fd, *args, **kwargs)
            name = "latest.txt" if events == ["file sync"] else "latest.json"
            if fault == f"short write while staging {name}" or (
                    fault == "write" and name == "latest.txt"):
                wrapped = mock.MagicMock(wraps=fh)
                wrapped.__enter__.return_value = wrapped
                wrapped.__exit__.side_effect = fh.__exit__
                if fault == "write":
                    wrapped.write.side_effect = OSError("synthetic write failure")
                else:
                    wrapped.write.side_effect = lambda payload: fh.write(payload[:len(payload) // 2])
                return wrapped
            return fh

        def sync(fd):
            event = "directory sync" if stat.S_ISDIR(os.fstat(fd).st_mode) else "file sync"
            events.append(event)
            if event == fault:
                raise OSError(f"synthetic {event} failure")
            real_sync(fd)

        def replace(src, dst):
            event = "second replace" if "first replace" in events else "first replace"
            events.append(event)
            if event == fault:
                raise OSError(f"synthetic {event} failure")
            real_replace(src, dst)
            if fault == f"{event} after rename":
                raise OSError(f"synthetic {fault} failure")

        def link(*_):
            events.append("link")
            self.assertIn("synthetic prune failure", txt.read_text(encoding="utf-8"))
            self.assertEqual(json.loads(data.read_text(encoding="utf-8"))["prune_errors"], inv.run.prune_errors)
            return "work item: updated"

        def unlink(path, **kwargs):
            if fail_unlink and Path(path).name.startswith(".tmp-"):
                raise OSError("synthetic staged file cleanup failure")
            return real_unlink(path, **kwargs)

        out = io.StringIO()
        with mock.patch.object(cli, "_build", return_value=inv), \
             mock.patch.object(cli, "_apply", return_value=inv.run), \
             mock.patch.object(report, "now_iso", return_value="current synthetic run"), \
             mock.patch.object(cli.os, "fdopen", side_effect=fdopen), \
             mock.patch.object(cli.os, "fsync", side_effect=sync), \
             mock.patch.object(cli.os, "replace", side_effect=replace), \
             mock.patch.object(cli.os, "unlink", side_effect=unlink), \
             mock.patch.object(cli, "_upsert_item", side_effect=link) as upsert:
            self.assertEqual(cli.cmd_report(args, inv.signals, out), 1)

        temp_files = list(out_dir.glob(".tmp-*"))
        self.assertEqual(len(temp_files), int(fail_unlink))
        self.assertCountEqual(out_dir.iterdir(), [txt, data, *temp_files])
        if fault is None:
            self.assertEqual(events, ["file sync", "file sync", "first replace",
                                      "second replace", "directory sync", "link"])
            upsert.assert_called_once()
            return
        upsert.assert_not_called()
        if fault.startswith("short write"):
            self.assertIn(fault, out.getvalue())
        else:
            self.assertIn(f"synthetic {fault} failure", out.getvalue())
        self.assertIn("synthetic prune failure", out.getvalue())
        summary = out.getvalue().splitlines()[0]
        sync_status = ("directory sync failed" if fault == "directory sync"
                       else "directory sync not attempted")
        self.assertTrue(summary.endswith(f"; {sync_status}"), summary)
        if fault in ("second replace", "directory sync"):
            self.assertEqual(json.loads(data.read_text(encoding="utf-8"))["generated_at"], "current synthetic run")
            self.assertIn("publication uncertain", summary)
            self.assertIn("latest.json: replaced;", summary)
        elif fault.startswith("first replace"):
            self.assertIn("publication uncertain", summary)
            self.assertIn("latest.json: replacement uncertain;", summary)
            if fault == "first replace":
                self.assertEqual(data.read_text(encoding="utf-8"), "prior JSON evidence")
            else:
                self.assertEqual(json.loads(data.read_text(encoding="utf-8"))["generated_at"],
                                 "current synthetic run")
        else:
            self.assertIn("publication failed before replacement", summary)
            self.assertEqual(data.read_text(encoding="utf-8"), "prior JSON evidence")
            self.assertIn("latest.json: unchanged", summary)
        if fault != "directory sync":
            self.assertEqual(txt.read_text(encoding="utf-8"), "prior text evidence")
            self.assertIn("latest.txt: replacement uncertain" if fault == "second replace"
                          else "latest.txt: unchanged", summary)
        else:
            self.assertIn("current synthetic run", txt.read_text(encoding="utf-8"))
            self.assertIn("latest.txt: replaced;", summary)


class TestReport(unittest.TestCase):
    def setUp(self):
        patcher=mock.patch.object(report.socket,'gethostname',return_value='synthetic-host')
        patcher.start(); self.addCleanup(patcher.stop)

    def fixture(self):
        co=inventory.Checkout(path='/synthetic/λ',root='/synthetic',workspace='/synthetic',kind='clone',cls='A',size_kb=10)
        return inventory.Inventory(roots=['/synthetic'],checkouts=[co],signals=ok_signals())

    def test_terminal_controls_are_escaped_but_json_identity_is_raw(self):
        value='λ\x1b]8;;https://synthetic.example\x07link\x1b]8;;\x07\r\nforged\trow'
        inv=self.fixture(); co=inv.checkouts[0]
        co.path='/synthetic/'+value; co.branch=value; co.last_commit=value
        co.reasons=[value]; co.notes=[value]; co.payloads=[{'path':value,'kb':1}]
        co.unpushed_commits=[value]; co.unpushed_hints=[value]; co.cls='C'
        inv.husks=[husks.Husk(path='/synthetic/husk-'+value,entries=[{'path':value,'kb':1,'payload':False}],git_dirs=[value],kept=value,note=value,outcome=value)]
        inv.empty_dirs=[empties.EmptyDir(path='/synthetic/empty-'+value,reason=value)]
        inv.prune={value:[value]}
        with mock.patch.object(report.os,'scandir',side_effect=OSError('synthetic root')):
            text=report.to_text(inv,'synthetic-time')
            data=report.to_json(inv,'synthetic-time')
        self.assertNotIn('\x1b',text); self.assertNotIn('\r',text); self.assertNotIn('\t',text)
        self.assertNotIn('\nforged',text)
        self.assertIn('λ',text); self.assertIn('\\nforged',text)
        self.assertEqual(data['checkouts'][0]['path'],co.path)
        self.assertEqual(data['husks'][0]['entries'][0]['path'],value)
        self.assertEqual(json.loads(json.dumps(data))['checkouts'][0]['reasons'],[value])

    def test_dry_refused_and_partial_receipts_agree(self):
        for mode in ('dry','refused','partial'):
            inv=self.fixture()
            gone=inventory.Checkout(path='/synthetic/gone',root='/synthetic',workspace='/synthetic',kind='worktree',cls='A',size_kb=20)
            inv.empty_dirs=[empties.EmptyDir(path='/synthetic/empty',removable=True)]
            inv.husks=[husks.Husk(path='/synthetic/stale',kb=30,stale=True),husks.Husk(path='/synthetic/cache',kb=10,payload_kb=7,removable=True)]
            if mode=='refused': inv.run=inventory.Run(refused=['synthetic incomplete source'])
            if mode=='partial':
                inv.run=inventory.Run(removed=[gone],skipped=1,outcomes=[{'path':'/synthetic/failure','outcome':'skipped: synthetic'}])
                inv.empty_dirs[0].removed=True
                inv.husks[0].removed=True; inv.husks[0].removed_what='directory'; inv.husks[0].removed_kb=30
                inv.husks[1].removed=True; inv.husks[1].removed_what='caches'; inv.husks[1].removed_kb=7
            with mock.patch.object(report.os,'scandir',side_effect=OSError('inaccessible')):
                data=report.to_json(inv,'synthetic-time'); text=report.to_text(inv,'synthetic-time')
            self.assertEqual(data['totals']['A']['count'],1)
            self.assertEqual(data['totals']['A']['kb'],10)
            self.assertEqual(data['removed_kb'],20 if mode=='partial' else 0)
            self.assertEqual(data['mode'],{'dry':'dry-run','refused':'refused','partial':'applied'}[mode])
            self.assertIn(data['summary'],text)
            self.assertIn('roots unreadable',data['summary'])
            if mode=='partial':
                self.assertEqual(len(data['husks_removed']),2)
                self.assertEqual(len(data['skipped']),1)
                self.assertIn('0 stale and removable',text)
                self.assertIn('0 cache-only and removable',text)
                self.assertIn('1 skipped',data['summary'])
            if mode=='refused': self.assertEqual(data['removed'],[])

    def test_scan_human_projection_and_json_outcome_identity(self):
        import io
        from workspace_gc import cli, remove
        for structured in (False,True):
            inv=self.fixture()
            inv.checkouts[0].path='/synthetic/unsafe\x1b\r\nforged'
            outcome='removed clone '+inv.checkouts[0].path
            args=cli.parser().parse_args(['scan','--apply','--root','/synthetic']+(['--json'] if structured else []))
            args.regenerable_file=None
            with mock.patch.object(cli,'_build',return_value=inv), mock.patch.object(inventory,'prune_targets',return_value=[]), mock.patch.object(remove,'remove_checkout',return_value=outcome), mock.patch.object(empties,'remove'), mock.patch.object(husks,'remove'):
                out=io.StringIO(); self.assertEqual(cli.cmd_scan(args,inv.signals,out),0)
            if structured:
                self.assertEqual(json.loads(out.getvalue())['removed'][0]['outcome'],outcome)
            else:
                self.assertNotIn('\x1b',out.getvalue()); self.assertNotIn('\r',out.getvalue())
                self.assertNotIn('\nforged',out.getvalue())

    def test_no_size_scan_retains_counts_with_zero_size_values(self):
        inv=self.fixture(); inv.checkouts[0].size_kb=0
        with mock.patch.object(report.os,'scandir',return_value=iter([])):
            data=report.to_json(inv,'synthetic-time')
        self.assertEqual(data['totals']['A']['count'],1)
        self.assertEqual(data['totals']['A']['kb'],0)
        self.assertEqual(data['removed_kb'],0)
        self.assertIn('1 removable (0K)',data['summary'])

    def test_remove_and_report_stdout_escape_untrusted_fields(self):
        import io, tempfile
        from workspace_gc import cli
        value='unsafe\x1b\r\nforged\trow'
        inv=self.fixture(); co=inv.checkouts[0]
        co.cls='C'; co.path='/synthetic/'+value
        co.reasons=[value]; co.unpushed_commits=[value]; co.unpushed_hints=[value]
        args=cli.parser().parse_args(['remove','--root','/synthetic',co.path])
        args.regenerable_file=None
        with mock.patch.object(cli,'_build',return_value=inv):
            out=io.StringIO(); self.assertEqual(cli.cmd_remove(args,inv.signals,out),1)
        for control in ('\x1b','\r','\t','\nforged'): self.assertNotIn(control,out.getvalue())
        with tempfile.TemporaryDirectory() as tmp:
            args=cli.parser().parse_args(['report','--out-dir',tmp,'--work-item','synthetic'])
            with mock.patch.object(cli,'_build',return_value=inv), mock.patch.object(inventory,'prune_targets',return_value=[]), mock.patch.object(cli,'_upsert_item',return_value=value):
                out=io.StringIO(); self.assertEqual(cli.cmd_report(args,inv.signals,out),0)
            for control in ('\x1b','\r','\t','\nforged'): self.assertNotIn(control,out.getvalue())
