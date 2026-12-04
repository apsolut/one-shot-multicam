"""Free trial runs on the hosted key: pool, one run per visitor (IP + cookie), per-run job cap, refunds,
top-up by raising MULTICAM_HOSTED_RUNS. No Comfy calls (no balance floor configured)."""
import pytest

from multicam.server import App


@pytest.fixture
def mk(tmp_path, monkeypatch):
    monkeypatch.setenv("TEST_OP_KEY", "op-key-not-real")
    monkeypatch.setenv("MULTICAM_JUDGE_CODE", "judge-code-for-tests")

    def make(runs=6, per_run=10, sub="a"):
        return App(tmp_path / sub, hosted_key_env="TEST_OP_KEY", public=True, hosted_access="judge", max_jobs=0,
                   trial_runs=runs, trial_jobs_per_run=per_run, judge_max_jobs=10)
    return make


def test_resolve_key_order(mk):
    A = mk()
    assert A.resolve_key("own", None) == ("own", False)
    assert A.resolve_key(None, None)[1] == "trial"
    assert A.resolve_key(None, "judge-code-for-tests")[1] == "judge"  # judge code still wins over the trial
    with pytest.raises(PermissionError):
        A.resolve_key(None, "wrong-code")
    assert mk(runs=0).trial_enabled is False


def test_pool_and_one_run_per_visitor(mk):
    A = mk(runs=6)
    for i in range(6):
        A.charge_trial(4, f"10.0.0.{i}", f"cookie{i}", f"proj{i}")
    assert A.trial_status("10.0.0.99", "new")["runs_left"] == 0
    with pytest.raises(PermissionError, match="used up"):
        A.charge_trial(4, "10.0.0.99", "new", "projX")
    A2 = mk(runs=6, sub="b")  # a fresh pool
    A2.charge_trial(4, "1.1.1.1", "c1", "p1")
    with pytest.raises(PermissionError, match="one per visitor"):
        A2.charge_trial(4, "1.1.1.1", "other-cookie", "p2")  # same IP, new project
    with pytest.raises(PermissionError, match="one per visitor"):
        A2.charge_trial(4, "2.2.2.2", "c1", "p2")  # same cookie, new IP
    st = A2.trial_status("1.1.1.1", None)
    assert st["used_by_you"] and st["runs_left"] == 5


def test_same_project_continues_until_cap(tmp_path, mk):
    A = mk(runs=6, per_run=10)
    A.charge_trial(1, "3.3.3.3", "c", "dub1")      # Dub translate
    A.charge_trial(8, "3.3.3.3", "c", "dub1")      # Dub generate: same run
    assert A.trial_status("9.9.9.9", None)["runs_left"] == 5
    with pytest.raises(PermissionError, match="covers up to 10"):
        A.charge_trial(2, "3.3.3.3", "c", "dub1")


def test_refund_releases_unused_run(mk):
    A = mk(runs=6)
    A.charge_trial(4, "4.4.4.4", "c", "p")
    A.refund_trial(4, "p")  # nothing reached Comfy (e.g. upload failed)
    st = A.trial_status("4.4.4.4", "c")
    assert st["runs_left"] == 6 and not st["used_by_you"]
    A.charge_trial(4, "4.4.4.4", "c", "p2")  # the visitor can still use their run
    A.refund_trial(1, "p2")                  # partial refund keeps the run
    assert A.trial_status("4.4.4.4", "c")["runs_left"] == 5


def test_top_up_by_raising_the_pool(mk):
    A = mk(runs=6)
    for i in range(6):
        A.charge_trial(4, f"5.0.0.{i}", None, f"q{i}")
    assert A.trial_status("x", None)["runs_left"] == 0
    B = mk(runs=12)  # same data dir / counter file, MULTICAM_HOSTED_RUNS=12
    assert B.trial_status("x", None)["runs_left"] == 6
    assert B.trial_status("5.0.0.0", None)["used_by_you"]  # earlier visitors still used theirs


def test_judge_ledger_is_separate(mk):
    A = mk(runs=6)
    A.charge_hosted(3, "6.6.6.6", judge=True)
    assert A.judge_used() == 3 and A.trial_status("6.6.6.6", None)["runs_left"] == 6


# ---------- several free runs per visitor (MULTICAM_TRIAL_RUNS_PER_VISITOR)
def mkn(tmp_path, monkeypatch, runs=30, per_visitor=4, sub="n"):
    monkeypatch.setenv("TEST_OP_KEY", "op-key-not-real")
    return App(tmp_path / sub, hosted_key_env="TEST_OP_KEY", public=True, hosted_access="judge", max_jobs=0,
               trial_runs=runs, trial_jobs_per_run=10, trial_runs_per_visitor=per_visitor)


def test_default_is_still_one_run_per_visitor(mk):
    A = mk()
    assert A.trial_runs_per_visitor == 1
    A.charge_trial(1, "7.7.7.7", "c", "p1")
    st = A.trial_status("7.7.7.7", "c")
    assert st["used_by_you"] and st["runs_per_visitor"] == 1 and st["runs_left_for_you"] == 0
    with pytest.raises(PermissionError, match=r"used your free run \(one per visitor\)"):
        A.charge_trial(1, "7.7.7.7", "c", "p2")


def test_four_runs_per_visitor_then_blocked(tmp_path, monkeypatch):
    A = mkn(tmp_path, monkeypatch)
    st = A.trial_status("1.2.3.4", "c")
    assert st == {"runs_total": 30, "runs_left": 30, "used_by_you": False, "runs_used_by_you": 0,
                  "runs_per_visitor": 4, "runs_left_for_you": 4, "jobs_per_run": 10}
    for k in range(4):
        A.charge_trial(2, "1.2.3.4", "c", f"p{k}")
        st = A.trial_status("1.2.3.4", "c")
        assert st["runs_used_by_you"] == k + 1 and st["runs_left_for_you"] == 3 - k
    assert st["used_by_you"] and st["runs_left"] == 26
    A.charge_trial(2, "1.2.3.4", "c", "p2")  # continuing one of your runs is fine
    with pytest.raises(PermissionError, match=r"used your 4 free runs \(4 per visitor\)"):
        A.charge_trial(1, "1.2.3.4", "c", "p9")
    with pytest.raises(PermissionError, match="4 per visitor"):
        A.charge_trial(1, "1.2.3.4", "new-cookie", "p9")  # same IP, new cookie
    with pytest.raises(PermissionError, match="4 per visitor"):
        A.charge_trial(1, "9.9.9.9", "c", "p9")  # same cookie, new IP
    A.charge_trial(1, "5.5.5.5", "other", "q1")  # another visitor still gets theirs
    assert A.trial_status("5.5.5.5", "other")["runs_left_for_you"] == 3


def test_ip_and_cookie_runs_are_merged(tmp_path, monkeypatch):
    A = mkn(tmp_path, monkeypatch, per_visitor=3)
    A.charge_trial(1, "1.1.1.1", "c1", "p1")
    A.charge_trial(1, "2.2.2.2", "c2", "p2")
    # same IP as run 1, same cookie as run 2: both count
    st = A.trial_status("1.1.1.1", "c2")
    assert st["runs_used_by_you"] == 2 and st["runs_left_for_you"] == 1
    A.charge_trial(1, "1.1.1.1", "c2", "p3")
    with pytest.raises(PermissionError, match="3 per visitor"):
        A.charge_trial(1, "1.1.1.1", "c2", "p4")


def test_global_pool_still_caps_visitors(tmp_path, monkeypatch):
    A = mkn(tmp_path, monkeypatch, runs=3, per_visitor=4)
    for k in range(3):
        A.charge_trial(1, "1.1.1.1", "c", f"p{k}")
    st = A.trial_status("1.1.1.1", "c")
    assert st["runs_left"] == 0 and st["runs_left_for_you"] == 0 and not st["used_by_you"]
    with pytest.raises(PermissionError, match="all 3 free runs are used up"):
        A.charge_trial(1, "1.1.1.1", "c", "p3")


def test_old_ledger_format_keeps_working(tmp_path, monkeypatch):
    """Ledgers written by the one-run version map an IP / cookie hash to ONE project key (a string)."""
    from multicam.util import save_json
    old = mkn(tmp_path, monkeypatch, per_visitor=1, sub="old")
    old.charge_trial(3, "8.8.8.8", "c", "old-proj")
    d = old._ledger()
    assert isinstance(d["trial"]["ips"][old._ip_id("8.8.8.8")], str)  # one run: still the old string format
    save_json(d, old.counter_file)
    A = mkn(tmp_path, monkeypatch, runs=30, per_visitor=4, sub="old")  # same data dir, new limit
    st = A.trial_status("8.8.8.8", "c")
    assert st["runs_used_by_you"] == 1 and st["runs_left_for_you"] == 3 and st["runs_left"] == 29
    A.charge_trial(1, "8.8.8.8", "c", "new-proj")
    t = A._ledger()["trial"]
    assert sorted(t["ips"][A._ip_id("8.8.8.8")]) == ["new-proj", "old-proj"] and t["used"] == 2
    A.refund_trial(1, "new-proj")  # nothing reached Comfy: run released, the old one stays
    t = A._ledger()["trial"]
    assert t["ips"][A._ip_id("8.8.8.8")] == "old-proj" and t["used"] == 1
    A.refund_trial(3, "old-proj")
    t = A._ledger()["trial"]
    assert A._ip_id("8.8.8.8") not in t["ips"] and t["used"] == 0


def test_ui_trial_helpers_and_copy():
    """app.js helpers read the new trial_status fields (and old servers' fields); the copy is right for 4."""
    import json
    import shutil
    import subprocess
    from pathlib import Path
    web = Path(__file__).resolve().parent.parent / "multicam" / "web"
    app, ux = (web / "app.js").read_text(), (web / "ux.js").read_text()
    a = app.index("const trialPer"); b = app.index("\n", app.index("const trialOk"))
    helpers = app[a:b]
    m = app.index("const outOfRuns"); out_re = app[m:app.index("\n", m)]
    assert "one per visitor" not in ux.split("trialPer() > 1 ?", 1)[1].split(":", 1)[0]
    assert "Up to ${trialPer()} free runs per visitor" in ux
    if not shutil.which("node"):
        pytest.skip("needs node")
    cases = [
        {"runs_total": 30, "runs_left": 30, "used_by_you": False, "runs_used_by_you": 0, "runs_per_visitor": 4,
         "runs_left_for_you": 4},
        {"runs_total": 30, "runs_left": 26, "used_by_you": True, "runs_used_by_you": 4, "runs_per_visitor": 4,
         "runs_left_for_you": 0},
        {"runs_total": 11, "runs_left": 5, "used_by_you": False},   # old server: no per-visitor fields
        {"runs_total": 11, "runs_left": 0, "used_by_you": True},
    ]
    js = (f"let cfg;{helpers};{out_re};const R=[];for (const t of {json.dumps(cases)}) {{ cfg={{trial:t}};"
          "R.push([trialPer(), trialMine(), trialUsed(), perVisitor(), trialOk()]); }"
          "R.push(outOfRuns(\"you've used your 4 free runs (4 per visitor).\"));console.log(JSON.stringify(R));")
    r = json.loads(subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True).stdout)
    assert r[0] == [4, 4, 0, "up to 4 per visitor", True]
    assert r[1] == [4, 0, 4, "up to 4 per visitor", True]   # all used: can still finish their own runs
    assert r[2] == [1, 5, 0, "one per visitor", True]
    assert r[3] == [1, 0, 1, "one per visitor", True]
    assert r[4] is True


def test_web_js_parses():
    import shutil
    import subprocess
    from pathlib import Path
    if not shutil.which("node"):
        pytest.skip("needs node")
    web = Path(__file__).resolve().parent.parent / "multicam" / "web"
    for f in ("app.js", "ux.js", "subpage.js", "history.js", "scene.js", "dub.js"):
        subprocess.run(["node", "--check", str(web / f)], check=True, capture_output=True)
