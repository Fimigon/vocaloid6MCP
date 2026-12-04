"""Record the audio effects VOCALOID6 itself writes for every style preset.

Style presets (.vsstyle) store audio effect parameters in their UI units, but a
.vpr stores them normalised to 0..1, and the mapping is per parameter (some are
not linear). Writing the raw values makes VOCALOID6 render silence, so this
script lets VOCALOID6 do the conversion once per preset: it applies each preset
to the selected part through the Part Inspector, saves, and reads the part
back. The result is src/vocaloid6_mcp/style_effects.json, used by apply_style.

Run with VOCALOID6 open on a scratch project whose first part is selected and
the Inspector closed:  .venv/Scripts/python.exe scripts/harvest_style_effects.py <scratch.vpr>
"""
import json
import os
import sys
import time
import zipfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from vocaloid6_mcp import ui, voicebanks  # noqa: E402

OUT = os.path.join(os.path.dirname(__file__), "..", "src", "vocaloid6_mcp", "style_effects.json")


def by_id(w, aid):
    return next((e for e in w.descendants() if e.element_info.automation_id == aid), None)


def style_search(w):
    return next(e for e in w.descendants()
                if e.element_info.automation_id == "xSearchTextBox" and e.parent().element_info.automation_id == "xStyleSearch")


def apply(w, name):
    box = style_search(w)
    box.set_edit_text(name)
    time.sleep(0.6)
    items = by_id(w, "xStyleListBox").descendants(control_type="ListItem")
    hit = next((i for i in items if any(t.window_text() == name for t in i.descendants(control_type="Text"))), None)
    if hit is None:
        return False
    hit.select()
    time.sleep(0.6)
    return True


def part_effects(path):
    seq = json.loads(zipfile.ZipFile(path).read("Project/sequence.json"))
    part = seq["tracks"][0]["parts"][0]
    return part.get("styleName"), part.get("audioEffects", [])


def main(scratch):
    scratch = os.path.abspath(scratch)
    w = ui.main_window()
    if by_id(w, "xStyleListBox") is None:
        by_id(w, "xShowInspectorButton").click_input()
        time.sleep(1.5)
    by_id(w, "xSearchTextBox").set_edit_text("")  # the singer search box comes first
    out = json.load(open(OUT, encoding="utf-8")) if os.path.exists(OUT) else {}
    styles = [s for s in voicebanks.list_styles() if s["id"] not in out]
    for n, s in enumerate(styles, 1):
        if not apply(w, s["name"]):
            print("not in list:", s["name"])
            continue
        before = os.path.getmtime(scratch)
        w.type_keys("^s")  # the menu helper refuses while the Inspector is open
        ui._wait(lambda: os.path.getmtime(scratch) != before, 10, 0.2)
        time.sleep(0.3)
        name, fx = part_effects(scratch)
        if name != s["name"]:
            print("mismatch:", s["name"], "->", name)
            continue
        out[s["id"]] = {"name": name, "audioEffects": fx}
        print(f"{n}/{len(styles)} {name}: {len(fx)} effects")
        json.dump(out, open(OUT, "w", encoding="utf-8"), ensure_ascii=False, indent=0)
    style_search(w).set_edit_text("")
    by_id(w, "xShowInspectorButton").click_input()


if __name__ == "__main__":
    main(sys.argv[1])
