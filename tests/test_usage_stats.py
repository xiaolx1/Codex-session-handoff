import concurrent.futures
import importlib.util
import json
import sqlite3
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


spec = importlib.util.spec_from_file_location("usage_stats", Path(__file__).resolve().parents[1]/"codex-handoff/plugins/codex-handoff/bin/usage_stats.py")
usage = importlib.util.module_from_spec(spec)
spec.loader.exec_module(usage)

NOW = 1797249600


def event(kind, payload, stamp=NOW-60):
    return {"type": kind, "timestamp": usage.dt.datetime.fromtimestamp(stamp, usage.dt.timezone.utc).isoformat(), "payload": payload}


def tokens(inp, cached=0, out=0):
    return {"input_tokens": inp, "cached_input_tokens": cached, "output_tokens": out, "reasoning_output_tokens": out//2}


def request(rid, inp=100, cached=60, out=20, model="A", stamp=NOW-60):
    return event("token_usage_record", {"thread_id": "one", "response_id": rid, "turn_id": "turn", "model": model, "usage": tokens(inp,cached,out)}, stamp)


def count(total=None, last=None, stamp=NOW-60, limits=None):
    return event("event_msg", {"type": "token_count", "info": {"total_token_usage":total,"last_token_usage":last}, "rate_limits": limits}, stamp)


def speed(ident, token=100, seconds=2, stamp=NOW-60, typ="AgentMessage"):
    return event("event_msg", {"type":"item_completed", "thread_id":"one", "turn_id":"turn", "item":{"type":typ,"id":ident,"content":"PRIVATE TEXT MUST NEVER BE CACHED"},"content_token_count":token,"started_at_ms":100000,"completed_at_ms":100000+seconds*1000}, stamp)


class UsageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.file = self.home/"sessions/one.jsonl"
        self.file.parent.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, records, file=None, mode="w"):
        file = file or self.file
        file.parent.mkdir(parents=True, exist_ok=True)
        with file.open(mode, encoding="utf-8") as f:
            for r in records:
                f.write(json.dumps(r)+"\n")

    def get(self):
        return usage.get_usage("one",codex_home=self.home,now=NOW)

    def period(self,key="session"):
        return next(p for p in self.get()["periods"] if p["key"]==key)

    def test_modern_dedup_and_cached_not_added_and_reasoning_not_added(self):
        self.write([request("r"),request("r"), count(tokens(100,60,20),tokens(100,60,20))])
        self.write([request("r")],self.home/"archived_sessions/fork.jsonl")
        p=self.period()
        self.assertEqual((p["input"],p["cached"],p["output"],p["total"]),(100,60,20,120))

    def test_legacy_cumulative_repeat_compaction_and_fork(self):
        rows=[event("session_meta",{"id":"one"}),count(tokens(100,60,20),tokens(100,60,20)),count(tokens(100,60,20),tokens(100,60,20),NOW-59),count(tokens(150,70,30),tokens(50,10,10),NOW-58),count(tokens(10,0,2),tokens(10,0,2),NOW-57)]
        self.write(rows)
        self.write(rows,self.home/"archived_sessions/copied.jsonl")
        p=self.period()
        self.assertEqual(p["total"],192)
        self.assertIn("可能不全",self.get()["note"])

    def test_first_cumulative_uses_last_not_inherited_history(self):
        self.write([event("session_meta",{"id":"one"}),count(tokens(1000,500,100),tokens(10,0,2))])
        self.assertEqual(self.period()["total"],12)

    def test_zero_and_no_speed(self):
        self.write([request("zero",0,0,0)])
        p=self.period()
        self.assertEqual(p["total"],0)
        self.assertIsNone(p["tps"])
        self.assertEqual(p["samples"],0)

    def test_weighted_speed_model_and_tool_filter(self):
        self.write([speed("s1",100,2),request("r1"),speed("s2",50,3),speed("short",100,.01),speed("tool",100,1,typ="CommandExecution"),request("r2",out=10,model="B",stamp=NOW-55),speed("s3",30,1,stamp=NOW-54)])
        p=self.period()
        self.assertEqual(p["samples"],3)
        self.assertEqual(p["tps"],30)
        # A turn belongs to its latest recorded model (real turns normally use one).
        self.assertEqual(sum(m["samples"] for m in p["models"]),3)

    def test_incremental_partial_line_truncation_archive_and_privacy(self):
        self.write([request("first"),speed("s")])
        self.assertEqual(self.period()["total"],120)
        with patch.object(usage,"_record",side_effect=AssertionError("cache reparsed")):
            self.assertEqual(self.period()["total"],120)
        self.write([request("second")],mode="a")
        with self.file.open("ab") as f:f.write(b'{"unfinished":')
        self.assertEqual(self.period()["total"],240)
        self.write([request("replacement",inp=7,cached=0,out=3)])
        self.assertEqual(self.period()["total"],10)
        dest=self.home/"archived_sessions/one.jsonl"
        dest.parent.mkdir()
        self.file.rename(dest)
        self.assertEqual(self.period()["total"],10)
        for f in (self.home/"session-handoff").iterdir():
            self.assertNotIn(b"PRIVATE TEXT",f.read_bytes())

    def test_concurrent_cache(self):
        self.write([request("r")])
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            results=list(pool.map(lambda _:self.get(),range(4)))
        self.assertTrue(all(r["periods"][0]["total"]==120 for r in results))

    def test_unchanged_refresh_reads_while_another_writer_holds_lock(self):
        self.write([request("r")])
        expected = self.get()
        writer = usage._open_cache(self.home)
        writer.execute("BEGIN IMMEDIATE")
        try:
            reader = sqlite3.connect(self.home/"session-handoff/usage-stats-v2.sqlite", timeout=.1)
            statements = []
            reader.set_trace_callback(statements.append)
            with patch.object(usage, "_open_cache", return_value=reader):
                self.assertEqual(self.get(), expected)
            self.assertFalse(any("BEGIN IMMEDIATE" in s for s in statements))
        finally:
            writer.rollback()
            writer.close()

    def test_inaccessible_subtree_preserves_cache_and_reports_incomplete(self):
        self.write([request("r")])
        self.get()
        original = usage.os.scandir
        def scandir(folder):
            if Path(folder) == self.file.parent:
                raise PermissionError("isolated test")
            return original(folder)
        with patch.object(usage.os, "scandir", side_effect=scandir):
            result = self.get()
        self.assertEqual(result["periods"][0]["total"], 120)
        self.assertIn("可能不全", result["note"])
        # A genuinely removed directory is still removed from the cache.
        self.file.unlink()
        self.file.parent.rmdir()
        self.assertEqual(self.period()["total"], 0)

    def test_inventory_is_rechecked_after_waiting_for_another_refresh(self):
        self.write([request("r")])
        self.get()
        self.write([request("appended")], mode="a")
        home = self.home
        source = self.file
        destination = home/"archived_sessions/moved.jsonl"
        destination.parent.mkdir()
        class WaitingConnection(sqlite3.Connection):
            def execute(db, sql, *args, **kwargs):
                if sql == "BEGIN IMMEDIATE" and not getattr(db, "injected", False):
                    db.injected = True
                    source.rename(destination)
                    other = usage._open_cache(home)
                    try:
                        usage._refresh(other, home)
                    finally:
                        other.close()
                return super().execute(sql, *args, **kwargs)
        db = sqlite3.connect(home/"session-handoff/usage-stats-v2.sqlite", factory=WaitingConnection)
        try:
            self.assertEqual(usage._refresh(db, home), 0)
            self.assertEqual(db.execute("SELECT path FROM files").fetchall(), [(str(destination.relative_to(home)),)])
        finally:
            db.close()
        self.assertEqual(self.period()["total"], 240)

    def test_partial_read_error_rolls_back_only_the_changed_file(self):
        self.write([request("original")])
        self.get()
        self.write([request("replacement", inp=1, cached=0, out=1), request("unread")])
        original = Path.open
        target = self.file
        class BrokenStream:
            def __init__(self, stream):
                self.stream, self.reads = stream, 0
            def __enter__(self):
                self.stream.__enter__()
                return self
            def __exit__(self, *args):
                return self.stream.__exit__(*args)
            def __getattr__(self, name):
                return getattr(self.stream, name)
            def readline(self):
                self.reads += 1
                if self.reads > 1:
                    raise OSError("isolated partial read")
                return self.stream.readline()
        def broken_open(path, mode="r", *args, **kwargs):
            stream = original(path, mode, *args, **kwargs)
            return BrokenStream(stream) if path == target and mode == "rb" else stream
        with patch.object(Path, "open", broken_open):
            result = self.get()
        self.assertEqual(result["periods"][0]["total"], 120)
        self.assertIn("可能不全", result["note"])
        self.assertEqual(self.period()["total"], 122)

    def test_inventory_is_stable_root_first_and_conflicting_copies_deduplicate(self):
        for folder, inp in (("sessions/z/child", 1), ("sessions/a", 2), ("sessions", 3), ("sessions/z", 4)):
            self.write([request("shared", inp=inp, cached=0, out=0)], self.home/folder/"copy.jsonl")
        db = usage._open_cache(self.home)
        try:
            usage._refresh(db, self.home)
            first = db.execute("SELECT path FROM files ORDER BY rowid").fetchall()
            self.assertEqual(first[0], (str(Path("sessions/copy.jsonl")),))
            usage._refresh(db, self.home)
            self.assertEqual(db.execute("SELECT path FROM files ORDER BY rowid").fetchall(), first)
        finally:
            db.close()
        self.assertEqual(self.period()["total"], 3)

    def test_segment_aggregation_matches_literal_boundaries_and_weighted_speeds(self):
        a, b = NOW-100, NOW-50
        windows = [("session", "session", None, NOW, None, None, None),
                   ("before", "before", a, b, None, None, None),
                   ("after", "after", b, NOW+20, None, None, None),
                   ("overlap", "overlap", a+20, NOW, None, None, None)]
        inputs = []
        rows = []
        for i, stamp in enumerate((a-1,a,a+19,a+20,b-1,b,b+1,NOW-1,NOW,NOW+1)):
            model = "codex-auto-review" if i%3 == 0 else "B" if i%2 else "A"
            r = request(str(i), inp=i+10, cached=2, out=i, model=model, stamp=stamp)
            s = speed(str(i), token=i+20, seconds=i+1, stamp=stamp)
            r["payload"]["turn_id"] = s["payload"]["turn_id"] = str(i)
            rows.extend((r,s))
            inputs.append((stamp, model, i))
        self.write(rows)
        with patch.object(usage, "_periods", return_value=list(windows)):
            actual = self.get()["periods"]
        for p, w in zip(actual, windows+[("all_time", "all", None, NOW, None, None, None)]):
            selected = [(m,i) for stamp,m,i in inputs if stamp <= NOW and (w[0] in ("session","all_time") or w[2] <= stamp < w[3])]
            normal = [(m,i) for m,i in selected if w[0] == "session" or m != "codex-auto-review"]
            self.assertEqual(p["total"], sum(10+2*i for m,i in normal))
            self.assertEqual(p["cached"], 2*len(normal))
            self.assertEqual(p["samples"], len(normal))
            self.assertEqual(p["tps"], round(sum(i+20 for m,i in normal)/sum(i+1 for m,i in normal), 2) if normal else None)
            self.assertEqual(p["auto_review_total"], sum(10+2*i for m,i in selected if w[0] != "session" and m == "codex-auto-review"))

    def test_actual_rate_windows_and_boundary_no_fake_previous(self):
        reset=NOW+60
        rate={"limit_id":"codex","primary":{"window_minutes":10080,"resets_at":reset,"used_percent":53},"secondary":{"window_minutes":300,"resets_at":reset,"used_percent":20}}
        self.write([request("at-start",stamp=reset-10080*60),request("before",stamp=reset-10080*60-1),count(stamp=NOW-1,limits=rate)])
        ps={p["key"]:p for p in self.get()["periods"]}
        self.assertEqual(ps["current"]["total"],120)
        self.assertEqual(ps["current"]["used_percent"],53)
        self.assertIn("current_300",ps)
        self.assertNotIn("previous",ps)
        old={"limit_id":"codex","primary":{"window_minutes":10080,"resets_at":reset-10080*60,"used_percent":88}}
        self.write([count(stamp=reset-10080*60-1,limits=old)],mode="a")
        self.assertEqual(self.period("previous")["total"],120)
        self.assertEqual(self.period("previous")["used_percent"],88)
        self.assertIn("snapshot",self.period("previous"))

    def test_expired_percentage_and_foreign_rate_limit(self):
        self.write([count(limits={"limit_id":"codex","primary":{"window_minutes":10080,"resets_at":NOW-1,"used_percent":90}}),count(limits={"limit_id":"other","primary":{"window_minutes":10,"resets_at":NOW+100,"used_percent":2}})])
        p=self.period("expired")
        self.assertIsNone(p["used_percent"])
        self.assertIn("已过期",p["label"])

    def test_local_day_and_rolling_range(self):
        self.write([request("r")])
        ps={p["key"]:p for p in self.get()["periods"]}
        self.assertEqual(ps["today"]["total"]+ps["yesterday"]["total"],120)
        self.assertIn("滚动",ps["week"]["label"])
        self.assertIn("+",self.get()["as_of"][-5:])

    def test_reordered_delayed_modern_without_last_matches_cumulative(self):
        modern=request("r",stamp=NOW-10)
        modern["payload"]["thread_token_usage"]=tokens(100,60,20)
        self.write([count(tokens(100,60,20),stamp=NOW-100),modern])
        self.assertEqual(self.period()["total"],120)
        self.write([modern,count(tokens(100,60,20),stamp=NOW-1)])
        self.assertEqual(self.period()["total"],120)

    def test_malformed_shapes_and_nonfinite_values_are_isolated(self):
        self.write([event("event_msg",{"type":"token_count","rate_limits":{"limit_id":"codex","primary":{"window_minutes":float("nan"),"resets_at":float("inf")}}}),event("event_msg",{"type":"item_completed","item":[]}),event("token_usage_record",[1]),event("token_usage_record",{"usage":"bad"}),request("good")])
        self.assertEqual(self.period()["total"],120)
        self.assertIn("可能不全",self.get()["note"])

    def test_all_speed_buckets_remove_internal_fields(self):
        self.write([request("r")])
        self.assertTrue(all(not k.startswith("_") for m in self.period()["models"] for k in m))

    def test_reset_drift_collapses_each_week_and_uses_latest_snapshot(self):
        length=10080*60;reset=NOW+60
        rows=[]
        for week in range(4):
            for drift in (0,4,7,6):
                rows.append((NOW-week*length+drift-10,10080,reset-week*length+drift,week*10+drift))
        periods=usage._periods(NOW,rows)
        cycles=[p for p in periods if p[0]=='current' or p[0].startswith('previous')]
        self.assertEqual(len(cycles),4)
        self.assertEqual(cycles[0][4],7)
        for a,b in zip(cycles,cycles[1:]):
            self.assertEqual(a[2],b[3])
            self.assertNotEqual(a[2],b[2])
        self.assertEqual(cycles[1][4],17)

    def test_mixed_thread_modern_authority(self):
        self.write([event('session_meta',{'id':'one'}),count(tokens(99,10,10),tokens(99,10,10),NOW-1000),request('r')])
        self.assertEqual(self.period()['total'],120)
        self.assertIn('较早旧段可能缺失',self.get()['note'])

    def test_timezone_offsets_same_instant_and_model_sanitized(self):
        row=request('r',model='https://private.example/person')
        row['timestamp']=usage.dt.datetime.fromtimestamp(NOW-60,usage.dt.timezone(usage.dt.timedelta(hours=-5))).isoformat()
        self.write([row])
        self.assertEqual(self.period()['total'],120)
        self.assertEqual(self.period()['models'][0]['model'],'未知')
        for f in (self.home/'session-handoff').iterdir():
            self.assertNotIn(b'private.example',f.read_bytes())

    def test_auto_review_excluded_from_periods_and_speed_but_session_is_literal(self):
        auto=request('auto',1000,0,100,model='codex-auto-review',stamp=NOW-20)
        auto['payload']['turn_id']='review'
        normal=request('normal',100,0,20,stamp=NOW-10)
        normal['payload']['turn_id']='normal'
        a=speed('auto-speed',1000,2,stamp=NOW-19);a['payload']['turn_id']='review'
        b=speed('normal-speed',40,2,stamp=NOW-9);b['payload']['turn_id']='normal'
        self.write([auto,a,normal,b])
        day=self.period('today')
        self.assertEqual(day['total'],120)
        self.assertEqual(day['tps'],20)
        self.assertEqual(day['samples'],1)
        self.assertEqual(day['auto_review_total'],1100)
        self.assertNotIn('codex-auto-review',[m['model'] for m in day['models']])
        self.assertEqual(self.period()['total'],1220)

    def test_all_time_all_sources_dedup_models_and_weighted_speed(self):
        old = NOW-90*86400
        self.write([request('main',100,60,20,stamp=old), speed('main-speed',100,2,stamp=old)])
        child = request('child',200,100,40,model='B',stamp=NOW-30)
        child['payload'].update(thread_id='child',turn_id='child-turn')
        child_speed = speed('child-speed',50,3,stamp=NOW-29)
        child_speed['payload'].update(thread_id='child',turn_id='child-turn')
        self.write([child,child_speed],self.home/'sessions/subagents/child.jsonl')
        self.write([request('main',100,60,20,stamp=old),request('archive',50,10,5,model='C',stamp=NOW-20)],self.home/'archived_sessions/archive.jsonl')
        p = self.period('all_time')
        self.assertEqual((p['input'],p['cached'],p['output'],p['total']),(350,170,65,415))
        self.assertEqual((p['samples'],p['tps']),(2,30))
        self.assertEqual(p['record_count'],3)
        self.assertTrue(p['has_data'])
        self.assertEqual(p['label'],'历史累计')
        self.assertEqual(p['range'],usage.dt.datetime.fromtimestamp(old).astimezone().strftime('%Y-%m-%d')+' 至今')
        self.assertIsNone(p['used_percent'])
        self.assertEqual(p['reset'],'')
        self.assertEqual({m['model'] for m in p['models']},{'A','B','C'})
        for field in ('input','cached','output','total','samples'):
            self.assertEqual(p[field],sum(m[field] for m in p['models']))
        self.assertEqual(next(m for m in p['models'] if m['model']=='B')['tps'],round(50/3,2))

    def test_all_time_empty_speed_only_and_measured_zero_are_distinct(self):
        p = self.period('all_time')
        self.assertEqual((p['total'],p['record_count'],p['range']),(0,0,'未记录'))
        self.assertFalse(p['has_data'])
        self.assertIsNone(p['tps'])
        self.write([speed('only-speed')])
        p = self.period('all_time')
        self.assertFalse(p['has_data'])
        self.assertEqual(p['range'],'未记录')
        self.assertEqual(p['samples'],1)
        self.write([request('zero',0,0,0,stamp=NOW)],mode='a')
        p = self.period('all_time')
        self.assertTrue(p['has_data'])
        self.assertEqual((p['total'],p['record_count']),(0,1))
        self.assertTrue(p['range'].endswith(' 至今'))

    def test_all_time_excludes_auto_review_future_and_accepts_now(self):
        auto=request('auto',999,0,1,model='codex-auto-review',stamp=NOW-300*86400)
        auto['payload']['turn_id']='auto'
        auto_speed=speed('auto-speed',999,1,stamp=NOW-300*86400)
        auto_speed['payload']['turn_id']='auto'
        self.write([auto,auto_speed,request('future',999,0,1,stamp=NOW+1),speed('future-speed',999,1,stamp=NOW+1),request('now',10,5,2,stamp=NOW),speed('now-speed',20,2,stamp=NOW)])
        p=self.period('all_time')
        self.assertEqual((p['input'],p['cached'],p['output'],p['total']),(10,5,2,12))
        self.assertEqual(p['record_count'],1)
        self.assertEqual(p['auto_review_total'],1000)
        self.assertEqual((p['samples'],p['tps']),(1,10))
        self.assertEqual(p['range'],usage.dt.datetime.fromtimestamp(NOW).astimezone().strftime('%Y-%m-%d')+' 至今')
        self.write([request('auto-only',model='codex-auto-review')])
        self.assertFalse(self.period('all_time')['has_data'])
        self.assertEqual(self.period('all_time')['range'],'未记录')

    def test_all_time_uses_authoritative_mixed_records_and_legacy_deltas_once(self):
        self.write([event('session_meta',{'id':'one'}),count(tokens(900,400,90),tokens(900,400,90),NOW-1000),request('modern')])
        legacy=[event('session_meta',{'id':'legacy'}),count(tokens(100,50,20),tokens(100,50,20),NOW-500),count(tokens(160,70,30),tokens(60,20,10),NOW-400)]
        self.write(legacy,self.home/'archived_sessions/legacy.jsonl')
        self.write(legacy,self.home/'sessions/copied.jsonl')
        p=self.period('all_time')
        self.assertEqual((p['input'],p['cached'],p['output'],p['total']),(260,130,50,310))
        self.assertEqual(p['record_count'],3)

    def test_all_time_does_not_sum_overlapping_rate_periods_or_future_authority(self):
        self.write([event('session_meta',{'id':'one'}),count(tokens(30,10,5),tokens(30,10,5),NOW-100),request('future',stamp=NOW+60),count(stamp=NOW-1,limits={'limit_id':'codex','primary':{'window_minutes':10080,'resets_at':NOW+300,'used_percent':80},'secondary':{'window_minutes':300,'resets_at':NOW+300,'used_percent':20}})])
        p=self.period('all_time')
        self.assertEqual(p['total'],35)
        self.assertEqual(p['record_count'],1)
        self.assertIsNone(p['used_percent'])
        self.assertNotIn('snapshot',p)


if __name__=="__main__":
    unittest.main()
