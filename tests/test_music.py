"""Music mode (BETA): the beat planner must never be a silent no-op. Synthetic media only (ffmpeg lavfi), no Comfy.
Before the fix: a clip with no trackable beat (quiet room, a cappella, silence) planned 0 inserts and the UI showed
"$0.00 · every insert already has a clip" with no Generate button; lyric times like 0:03 or 3,2 crashed analyze;
a clip without an audio track failed with a raw ffmpeg CalledProcessError."""
import shutil
import subprocess
from pathlib import Path

import pytest

if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
    pytest.skip("needs ffmpeg", allow_module_level=True)
pytest.importorskip("librosa")
pytest.importorskip("cv2")

from multicam.music import MusicParams, build_music_plan, lyric_words, parse_time  # noqa: E402

BEAT = "aevalsrc=0.9*sin(2*PI*60*t)*exp(-25*mod(t\\,0.5))+0.3*sin(2*PI*220*t)*lt(mod(t\\,0.25)\\,0.03):s=22050:d={d}"


def clip(tmp: Path, name: str, d: float, audio: str | None) -> Path:
    out = tmp / name
    cmd = ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"testsrc2=s=180x320:r=15:d={d}"]
    if audio:
        cmd += ["-f", "lavfi", "-i", audio.format(d=d), "-shortest", "-c:a", "aac"]
    subprocess.run(cmd + ["-c:v", "libx264", "-pix_fmt", "yuv420p", str(out)], check=True)
    return out


def inserts(plan):
    return [s for s in plan["shots"] if s["cam"] != "A"]


def test_parse_time_formats():
    assert parse_time("8") == 8.0
    assert parse_time(" 3.25 ") == 3.25
    assert parse_time("3,2") == pytest.approx(3.2)
    assert parse_time("0:03") == 3.0
    assert parse_time("1:02.5") == 62.5
    for bad in ("", "abc", "1:2:3:4", "Verse 1"):
        with pytest.raises(ValueError):
            parse_time(bad)


def test_lyric_words_skips_bad_lines_instead_of_crashing():
    bad = []
    w = lyric_words(["0:03-0:05=hello there", "1,5=la", "Chorus=oh oh", "7.0-6.0=backwards", "9.0="], 0.3, bad=bad)
    assert [x["text"] for x in w] == ["la", "hello", "there"]  # sorted by time
    assert w[0]["start"] == 1.5 and w[1]["start"] == 3.0 and w[2]["end"] == 5.0
    assert bad == ["Chorus=oh oh", "7.0-6.0=backwards", "9.0="]
    assert [x["i"] for x in w] == [0, 1, 2]
    assert {x["phrase"] for x in w} == {0, 1}  # phrases numbered over the lines that parsed


def test_beat_track_clip_gets_beat_cuts(tmp_path):
    plan, _ = build_music_plan(clip(tmp_path, "beat.mp4", 10, BEAT), MusicParams())
    assert plan["beat_source"] == "tracked" and 100 <= plan["tempo"] <= 140
    ins = inserts(plan)
    assert len(ins) >= 2
    beats = plan["beats"]
    for s in ins:  # every insert starts and ends on a tracked beat (frame-quantized)
        assert min(abs(s["start"] - b) for b in beats) < 0.05 and min(abs(s["end"] - b) for b in beats) < 0.05
        assert 1.0 - 0.05 <= s["end"] - s["start"] <= 2.0 + 0.05
    assert plan["note"] == ""


def test_silent_clip_falls_back_to_grid_not_zero_inserts(tmp_path):
    plan, _ = build_music_plan(clip(tmp_path, "quiet.mp4", 10, "anullsrc=r=22050:cl=mono:d={d}"), MusicParams())
    assert plan["beat_source"] == "grid"
    assert len(inserts(plan)) >= 2 and plan["chunks"]
    assert "No clear beat" in plan["note"]


def test_short_clip_explains_why_there_are_no_inserts(tmp_path):
    plan, _ = build_music_plan(clip(tmp_path, "short.mp4", 3, BEAT), MusicParams())
    assert inserts(plan) == []
    assert "Music needs at least" in plan["note"]


def test_clip_without_audio_track_says_so(tmp_path):
    with pytest.raises(ValueError, match="no sound"):
        build_music_plan(clip(tmp_path, "mute.mp4", 6, None), MusicParams())


def test_bad_lyrics_reported_in_plan_note(tmp_path):
    plan, tr = build_music_plan(clip(tmp_path, "beat.mp4", 8, BEAT), MusicParams(),
                                lyrics=["0:02-0:03=la la", "Verse one=hey"])
    assert tr["text"] == "la la"
    assert "Skipped 1 lyric line" in plan["note"]


def test_server_exposes_plan_note(tmp_path):
    pytest.importorskip("fastapi")
    from multicam.server import App
    src = clip(tmp_path, "quiet.mp4", 10, "anullsrc=r=22050:cl=mono:d={d}")
    A = App(tmp_path / "data")
    with open(src, "rb") as fh:
        p = A.create("quiet.mp4", fh, "music", None, None, None)
    A.analyze(p)
    st = A.public(p)
    assert st["steps"]["plan"]["status"] == "done" and "No clear beat" in st["steps"]["plan"]["msg"]
    assert "No clear beat" in st["plan"]["note"]
    assert any(s["cam"] != "A" for s in st["plan"]["shots"])
    assert st["estimate"]["jobs"] >= 2


# ---------- no wides over singing (same rule as Talk: no wides over speech)
from multicam.assemble import cam_tag  # noqa: E402
from multicam.continuity import guard_shots, speaking  # noqa: E402
from multicam.music import lyric_spans, sound_spans  # noqa: E402
from multicam.plan import assign_angles  # noqa: E402

ALL_SUNG = ["0.3-2.4=It's sunny on a summer day", "2.4-3.1=I see", "3.1-6.4=and I want to sit down under the tree",
            "6.4-8.4=and drink my lemonade", "8.4-10.0=so am I hot"]


def overlaps_sung(plan, s):
    return speaking([{"start": a, "end": b} for a, b in plan["vocal_spans"]], s["start"], s["end"])


def test_wide_never_planned_over_lyrics(tmp_path):
    """The Music example bug: v1 planned CAM C (wide) over 'drink my lemonade'."""
    plan, _ = build_music_plan(clip(tmp_path, "beat.mp4", 10.04, BEAT), MusicParams(), lyrics=ALL_SUNG,
                               angle_names={"B": "profile", "C": "wide"})
    assert plan["vocal_source"] == "lyrics" and plan["params"]["silent_only"] == ["C"]
    assert plan["vocal_spans"][0] == [0.3, 2.4] and plan["vocal_spans"][-1] == [8.4, 10.0]
    ins = inserts(plan)
    assert len(ins) >= 2
    for s in ins:
        assert overlaps_sung(plan, s) and s["voiced"]
        assert s["cam"] != "C", s


def test_wide_pin_over_lyrics_is_ignored(tmp_path):
    plan, _ = build_music_plan(clip(tmp_path, "beat.mp4", 10.04, BEAT), MusicParams(), lyrics=ALL_SUNG,
                               pins=["m01=C", "m02=C"])
    assert [s["cam"] for s in inserts(plan)] and all(s["cam"] != "C" for s in inserts(plan))


def test_no_lyrics_audible_track_counts_as_sung(tmp_path):
    """Without lyrics we can't tell singing from the backing track: every audible stretch blocks wides."""
    plan, _ = build_music_plan(clip(tmp_path, "beat.mp4", 10, BEAT), MusicParams())
    assert plan["vocal_source"].startswith("audio level")
    assert plan["vocal_spans"] and plan["vocal_spans"][0][0] < 0.5 and plan["vocal_spans"][-1][1] > 9.5
    assert inserts(plan) and all(s["cam"] != "C" for s in inserts(plan))


def test_wides_allowed_in_silent_gaps(tmp_path):
    plan, _ = build_music_plan(clip(tmp_path, "quiet.mp4", 10, "anullsrc=r=22050:cl=mono:d={d}"), MusicParams())
    assert plan["vocal_spans"] == []
    assert "C" in [s["cam"] for s in inserts(plan)]  # nothing sung: B/C alternate as before


def test_sound_spans_finds_the_gap(tmp_path):
    # 0-3 s tone, 3-6 s silence, 6-9 s tone
    src = clip(tmp_path, "gap.mp4", 9, "aevalsrc=0.5*sin(2*PI*440*t)*(lt(t\\,3)+gte(t\\,6)):s=22050:d={d}")
    sp = sound_spans(src, MusicParams())
    assert len(sp) == 2
    assert abs(sp[0][1] - 3.0) < 0.15 and abs(sp[1][0] - 6.0) < 0.15


def test_assign_angles_wide_only_on_unvoiced_inserts():
    ins = [{"chunk": f"m0{k}", "words": "", "voiced": v} for k, v in enumerate([True, False, True, False])]
    assign_angles(ins, ["B", "C"], {}, silent_only=["C"])
    assert [i["angle"] for i in ins] == ["B", "C", "B", "C"]


def test_lyric_spans_are_whole_lines():
    w = lyric_words(["1.0-2.0=la la la", "4.0-5.5=hey"], 0.3)
    assert lyric_spans(w) == [[1.0, 2.0], [4.0, 5.5]]


def test_render_guard_swaps_wide_over_singing_but_keeps_it_in_a_gap():
    """A manual edit / pin that puts a wide over a sung span is caught at render, even with no lyric words."""
    plan = {"angle_names": {"A": "real", "B": "profile", "C": "wide"}, "params": {"silent_only": ["C"]},
            "vocal_spans": [[0.0, 4.0], [7.0, 10.0]],
            "shots": [{"i": 0, "cam": "A", "start": 0.0, "end": 2.0},
                      {"i": 1, "cam": "C", "start": 2.0, "end": 3.5, "chunk": "m01"},
                      {"i": 2, "cam": "A", "start": 3.5, "end": 4.5},
                      {"i": 3, "cam": "C", "start": 4.5, "end": 6.0, "chunk": "m02"},
                      {"i": 4, "cam": "A", "start": 6.0, "end": 10.0}]}
    clips = {"m01": {"path": "x.mp4", "angle": "C", "src_start": 1.0, "preset": "wide"},
             "m02": {"path": "y.mp4", "angle": "C", "src_start": 3.5, "preset": "wide"}}
    out, rep = guard_shots(plan, clips, [], check=False, log=lambda *_: None)
    assert out["shots"][1]["cam"] == "A" and rep[0]["reason"] == "wide over singing"
    assert out["shots"][3]["cam"] == "C"  # instrumental gap: the wide stays
    assert len(rep) == 1


def test_ai_base_label_is_not_called_real():
    assert cam_tag("A", "", False, "(AI base)") == "CAM A (AI base)"
    assert cam_tag("A", "", False) == "CAM A  real"
    assert cam_tag("B", "profile", True, "(AI base)") == "CAM B  profile (AI)"


def test_music_example_copy_is_honest():
    root = Path(__file__).resolve().parents[1]
    ux = (root / "multicam/web/ux.js").read_text()
    line = next(x for x in ux.splitlines() if x.strip().startswith("music: {loop"))
    assert "ex_music.mp4" in line and "Real take" not in line
    cap = ux.split("music: {loop", 1)[1].split("},", 1)[0]
    assert "AI-generated" in cap and "not a real phone take" in cap
    gal = (root / "docs/index.html").read_text()
    entry = next(x for x in gal.splitlines() if 'id: "music"' in x)
    assert "AI-generated" in entry and "re-shoot" in entry and "real take" not in entry.lower()
