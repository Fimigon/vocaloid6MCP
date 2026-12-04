"""VOCALOID6 MCP server (stdio). Every tool description and error is English, then Japanese."""

import functools
import json
import os
import re
from typing import Annotated

import pydantic_core
from mcp.types import ToolAnnotations
from .schema import FastMCP
from pydantic import BaseModel, Field

from . import __version__, app, live, tlp, tunelab, ui, voicebanks, vpr, vsqx
from . import lyrics as lyric_text
from .errors import VocaloidError

INSTRUCTIONS = """\
Control VOCALOID6 and write VOCALOID3/4/5/6 projects, in English or Japanese.
1. Call vocaloid_status first. Live tools drive the running VOCALOID6 editor through Windows UI Automation.
   Project tools take an optional `path`: with a .vpr path they edit that file directly (VOCALOID6 may be closed);
   without it they edit the project open in VOCALOID6 (save there -> edit the file -> reload, one undo step each).
2. Time is in ticks: 480 = quarter note (1920 = one 4/4 bar). Part positions are absolute; note positions are
   relative to their part. Pitch: MIDI number or name, C4 = 60.
3. Indexes count from 0: track, part (within its track), note (within its part, sorted by position).
4. Voicebanks: list_voicebanks. kind "ai" (VOCALOID6 AI banks: VOCALOID:AI tracks, several languages each) or
   "classic" (VOCALOID3/4/5 banks: VOCALOID tracks, one language each). add_track picks the right track type.
5. Lyrics: Japanese = one mora per note (ー becomes a "-" note that holds the vowel). English/Spanish = one
   syllable per note: hyphenate words ("hel-lo") and they become VOCALOID's form "hel-" + "lo". A multi-syllable
   word on one note, or a "-" hold note outside Japanese, sings as "u:" (hold: set the vowel as phoneme).
   Chinese = one hanzi or pinyin syllable per note; Korean = one syllable per note. VOCALOID6 works out the phonemes itself when it loads the project, so
   phonemes read back as null until then. Give `phoneme` only to override the pronunciation (it gets protected).
6. export_wav renders audio; export_project writes .mid, .vsqx (VOCALOID3/4 editors, classic tracks only) or .tlp
   (TuneLab). VOCALOID2 is not supported. After path= edits to the open project, open_project(reload=true, force=true) first.
7. Live tools bring VOCALOID6 to the front while they open its menus, so keys the user types then go to VOCALOID6.
   Before using live tools, ask the user not to type or click until you are done; prefer path= edits otherwise.
8. Before a song task, call usage_guide once for the full workflow and quality rules (skip it if the vocaloid6 skill is loaded).

VOCALOID6 を操作し、VOCALOID3/4/5/6 のプロジェクトを英語・日本語で作成します。
1. まず vocaloid_status を呼んでください。ライブ操作は Windows の UI オートメーションで VOCALOID6 エディターを操作します。
   プロジェクト系ツールは任意の `path` を取ります。.vpr のパスを渡すとそのファイルを直接編集し（VOCALOID6 は閉じたままで可）、
   省略すると VOCALOID6 で開いているプロジェクトを編集します（保存→ファイル編集→再読み込み。1回の呼び出しが1回の取り消し単位）。
2. 時間はティック単位：四分音符 = 480（4/4 の1小節 = 1920）。パート位置は絶対位置、音符位置はパート先頭からの相対値。音高は MIDI 番号か音名（C4 = 60）。
3. 番号は 0 から：track、part（トラック内）、note（パート内、位置順）。
4. 音源は list_voicebanks で確認。kind "ai"（VOCALOID6 の AI 音源：VOCALOID:AI トラック、複数言語）と
   "classic"（VOCALOID3/4/5 音源：VOCALOID トラック、1言語）。add_track が適切なトラック種別を選びます。
5. 歌詞：日本語は1音符1モーラ（「ー」は母音を伸ばす "-" 音符）。英語・スペイン語は1音符1音節で、hel-lo のように
   ハイフンで区切ると VOCALOID 形式の "hel-" + "lo" になります。複数音節の単語を1音符に置いたり、日本語以外で "-" の
   伸ばし音符を使うと "u:" になります（伸ばしは母音を phoneme に指定）。中国語は1音符1字（またはピンイン1音節）、韓国語は1音符1音節。発音記号は VOCALOID6 が
   読み込み時に自動で付けるため、それまでは null です。発音を変えたいときだけ `phoneme` を指定してください（保護されます）。
6. export_wav は音声を書き出し、export_project は .mid・.vsqx（VOCALOID3/4 用、VOCALOID トラックのみ）・.tlp（TuneLab）を
   書き出します。VOCALOID2 には対応していません。開いているプロジェクトを path= で編集した後は先に open_project(reload=true, force=true)。
7. ライブ操作はメニューを開く間 VOCALOID6 を前面に出すため、そのときのユーザーの入力は VOCALOID6 に届きます。
   ライブ操作の前に、終わるまでキーボードやマウスに触れないようユーザーに伝えてください。難しければ path= で編集してください。
8. 曲作りの前に usage_guide を一度呼び、手順と品質ルールの全文を読んでください（vocaloid6 スキルを読み込み済みなら不要）。
"""

mcp = FastMCP("vocaloid6", instructions=INSTRUCTIONS, log_level="WARNING")
mcp._mcp_server.version = __version__  # FastMCP would report the MCP SDK's version


def _tool(title: str, read_only: bool = False, destructive: bool = False, idempotent: bool = False):
    """mcp.tool() with MCP annotations that turns unexpected exceptions into bilingual errors."""
    def deco(fn):
        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            try:
                r = fn(*args, **kwargs)
                # one JSON text block: FastMCP would send a list as one block per item (none when empty)
                return pydantic_core.to_json(r, fallback=str, indent=2).decode() if isinstance(r, list) else r
            except VocaloidError:
                raise
            except Exception as e:  # noqa: BLE001 - surface anything else in both languages
                raise VocaloidError(f"{type(e).__name__}: {e}", f"予期しないエラー {type(e).__name__}: {e}") from e
        hints = ToolAnnotations(title=title, readOnlyHint=read_only, destructiveHint=destructive and not read_only,
                                idempotentHint=idempotent or read_only, openWorldHint=False)
        return mcp.tool(title=title, annotations=hints, structured_output=False)(wrapper)
    return deco


Pitch = int | str
_PITCH = "MIDI number or note name (C4 = 60). / MIDI 番号または音名（C4 = 60）"
_PATH = (".vpr file to edit directly, e.g. C:/songs/demo.vpr (VOCALOID6 may be closed); omit to edit the project open "
         "in VOCALOID6. / 直接編集する .vpr ファイル。省略すると VOCALOID6 で開いているプロジェクトを編集")
FilePath = Annotated[str | None, Field(description=_PATH)]
TrackIdx = Annotated[int, Field(description="Track index, from 0 (see get_project). / トラック番号（0 から）")]
PartIdx = Annotated[int, Field(description="Part index within the track, from 0, in position order. / トラック内のパート番号（0 から、位置順）")]
Language = Annotated[str | None, Field(description="Singing language of an AI voice: ja, en, ko, es or zh (one the bank sings); "
                                       "classic banks ignore it. / AI 音源の言語（ja/en/ko/es/zh）")]
LyricLanguage = Annotated[str, Field(description="Lyric language for splitting: auto (detect), ja, en, es, zh or ko. "
                                     "/ 分割に使う言語（auto で自動判定）")]
Overwrite = Annotated[bool, Field(description="Replace the output file if it exists (default false: refuse). / 既存ファイルを置き換える")]


class NoteIn(BaseModel):
    position: int = Field(description="Start tick, relative to the part. / パート先頭からの開始ティック")
    duration: int = Field(description="Length in ticks (480 = quarter note). / 長さ（ティック、480 = 四分音符）")
    tone: Pitch = Field(description=_PITCH)
    lyric: str = Field("a", description="Lyric. / 歌詞")
    phoneme: str | None = Field(None, description="Optional phoneme override, e.g. 'h @ l @U' (protected). / 発音記号の指定（任意、保護されます）")
    velocity: int = Field(64, description="Velocity 0..127: consonant length, VOCALOID tracks only. / ベロシティ 0〜127（子音の長さ、VOCALOID トラックのみ）")
    language: str | None = Field(None, description="ja/en/ko/es/zh (AI voices only). / 言語（AI 音源のみ）")


class Vibrato(BaseModel):
    type: int | None = Field(None, description="Vibrato type (0 = none, 1..), VOCALOID tracks only. / ビブラートの種類（0 = なし、VOCALOID トラックのみ）")
    duration: int | None = Field(None, description="Ticks at the end of the note that get vibrato; 0 = none heard. / 音符末尾のビブラートの長さ（ティック、0 = 効かない）")
    depth: int | None = Field(None, description="Depth 0..127. / 深さ 0〜127")
    rate: int | None = Field(None, description="Rate 0..127. / 速さ 0〜127")


class NoteEdit(BaseModel):
    index: int = Field(description="Note index in the part. / パート内の音符番号")
    position: int | None = Field(None, description="New start tick. / 新しい開始ティック")
    duration: int | None = Field(None, description="New length in ticks. / 新しい長さ")
    tone: Pitch | None = Field(None, description=_PITCH)
    lyric: str | None = Field(None, description="New lyric (pronunciation is recomputed). / 新しい歌詞（発音は再計算）")
    phoneme: str | None = Field(None, description="Phoneme override; '' gives it back to VOCALOID6. / 発音記号。'' で自動に戻す")
    velocity: int | None = Field(None, description="Velocity 0..127: consonant length, VOCALOID tracks only. / ベロシティ（子音の長さ、VOCALOID トラックのみ）")
    language: str | None = Field(None, description="ja/en/ko/es/zh (AI voices only). / 言語（AI 音源のみ）")
    vibrato: Vibrato | None = Field(
        None, description="Manual vibrato. VOCALOID tracks: type + duration + depth + rate. VOCALOID:AI tracks: duration "
        "(e.g. half the note) + depth + rate, no type; this is the audible long-note vibrato. "
        "/ 手動ビブラート。VOCALOID:AI トラックでは type なしで duration（例: 音符の半分）・depth・rate")
    ai_vibrato: bool | None = Field(None, description="AI auto-vibrato on/off (VOCALOID:AI tracks). / AI ビブラートの有効・無効")
    ai_exp: dict[str, float] | None = Field(  # keys listed as properties: Gemini rejects an object without any
        None, json_schema_extra={"properties": {k: {"type": "number"} for k in vpr.AI_EXP_KEYS}}, description="VOCALOID:AI note settings 0..1 (0.5 = unchanged), e.g. {'amplitudeEnd': 0.3}. "
        "vibratoLeading/FollowingDepth only scale the AI's own auto-vibrato (little on short notes). Keys: "
        "vibratoLeadingDepth, vibratoFollowingDepth, amplitudeWhole/Start/End, pitchFine, pitchDriftStart/End, "
        "pitchScalingCenter/Origin, pitchTransitionStart/End. / AI 音符の設定 0〜1（0.5 = 変更なし）")
    timing: list[int | None] | None = Field(
        None, description="Timing tool (VOCALOID:AI): ticks from the note start for each phoneme's start, then the end "
        "of the sound; null = automatic. 'r e' on a 960-tick note: [null, 119, 840] = vowel a 16th late, sound ends a "
        "16th early. [] = all automatic. Cleared when lyric or phoneme changes. / タイミングツール: 各音素の開始と音の終わり"
        "（音符の先頭からのティック、null = 自動）")


def _do(path: str | None, fn) -> dict:
    """Apply fn(seq) to a .vpr file (path) or to the project open in VOCALOID6 (live)."""
    if path:
        path = os.path.abspath(path)
        seq = vpr.load(path)
        result = fn(seq)
        vpr.save(path, seq)
        return {"result": result, "path": path, "mode": "file"}
    out = ui.run(live.edit, fn)
    if not out["dialogs"]:
        out.pop("dialogs")
    return out


def _get(path: str | None, fn):
    if path:
        return fn(vpr.load(path))
    result, _ = ui.run(live.read, fn)
    return result


def _choice(name: str, value: str | None, allowed: tuple[str, ...]) -> None:
    """Bilingual error for a bad choice (a Literal type would fail in pydantic, in English only)."""
    if value is not None and value not in allowed:
        raise VocaloidError(f"{name} must be one of {', '.join(allowed)}, not {value!r}",
                            f"{name} は {'・'.join(allowed)} のいずれかです（{value!r} は不可）")


def _split(text: str, language: str) -> tuple[list[str], list[str], str]:
    tokens, warnings, lang = lyric_text.split_lyrics(text, language)
    if not tokens:
        raise VocaloidError("No lyrics found in the text", "テキストに歌詞が見つかりません")
    return tokens, warnings, lang


# ======================= app =======================

@_tool("VOCALOID6 status", idempotent=True)
def vocaloid_status(
    check: Annotated[bool, Field(description="Also check that every menu and button the live tools use exists in this "
                                 "VOCALOID6 version (opens its menus; needs a project open). / ライブ操作が使うメニューと"
                                 "ボタンがあるかも確認します")] = False,
) -> dict:
    """Report whether VOCALOID6 is running, which project and screen it shows, any open dialogs, whether TuneLab is
    installed, and a `hint` with the next step. Call this first. Use check=true after a VOCALOID6 update or when a
    live tool says a menu or button was not found. Without check it only reads; check=true opens and closes
    VOCALOID6's menus and brings it to the front, so the user must not type meanwhile. Returns {running, pids, exe, window, home_screen,
    project, open_dialogs, hint, tunelab} and, with check=true, check: {ok, found, missing, tunelab}.
    / VOCALOID6 が起動しているか、開いているプロジェクトと画面、ダイアログ、TuneLab の有無、次にすべきこと（hint）を
    返します。最初に呼んでください。check=true でライブ操作が使うメニューとボタンも確認します（VOCALOID6 を前面に出してメニューを開くため、その間は
    入力しないでください）。"""
    out = {**app.status(), "tunelab": tunelab.status()}
    if check:
        if not out["running"]:
            out["check"] = {"ok": False, "error": "VOCALOID6 is not running / VOCALOID6 が起動していません"}
            return out
        out["check"] = ui.run(ui.self_check)
        try:
            out["check"]["tunelab"] = tunelab.engines()
        except Exception as e:  # noqa: BLE001 - optional extra: never fail the VOCALOID6 check because of TuneLab
            out["check"]["tunelab"] = {"installed": tunelab.find_cli() is not None, "error": str(e)}
    return out


_GUIDE_NOTE = ("\n\n---\nNote for agents without the skill: files this guide mentions next to it (voicebanks.md, "
               "mix_stems.py, scripts/) live in the skill folder of the repository and are not part of this server. "
               "Skip the steps that need them if they are not available.\n")


FRONT_MATTER = re.compile(r"\A---[ \t]*\r?\n(?:.*?\r?\n)??---[ \t]*(?:\r?\n|\Z)", re.S)  # empty or at end of file too


def _guide_text() -> str:
    """skill/SKILL.md without its front matter (bundled next to this file in wheels and the single-file build)."""
    here = os.path.dirname(os.path.abspath(__file__))
    for p in (os.path.join(here, "SKILL.md"), os.path.join(here, "..", "..", "skill", "SKILL.md")):
        if os.path.isfile(p):
            with open(p, encoding="utf-8") as f:
                text = f.read()
            return re.sub(FRONT_MATTER, "", text, count=1).lstrip() + _GUIDE_NOTE
    raise VocaloidError("Usage guide not found", "使い方ガイドが見つかりません")


@_tool("Usage guide", read_only=True)
def usage_guide() -> str:
    """Return the full workflow and quality rules for making good vocals with this server as Markdown (the same text
    as the vocaloid6 Claude skill): lyrics, melody, singer choice, timing, pitch, expression, export and checks.
    Read it once before a song task; skip it if the skill is already loaded. Read-only; VOCALOID6 is not needed.
    / この MCP で良い歌声を作るための手順と品質ルールの全文（Claude 用スキルと同じ Markdown）。曲作りの前に一度読んで
    ください（読み取りのみ）。"""
    return _guide_text()


@_tool("Open or reload project", destructive=True)
def open_project(
    path: Annotated[str | None, Field(description=".vpr or .vsqx file to open, e.g. C:/songs/demo.vpr. Omit to only "
                                      "start VOCALOID6. / 開く .vpr または .vsqx。省略すると起動のみ")] = None,
    reload: Annotated[bool, Field(description="Re-read the project already open from disk (File > Revert) instead of "
                                  "opening one; no path. / 開いているプロジェクトをディスクから読み直す")] = False,
    force: Annotated[bool, Field(description="Discard unsaved changes in VOCALOID6 instead of refusing. / VOCALOID6 の"
                                 "未保存の変更を破棄する")] = False,
) -> dict:
    """Open a .vpr or .vsqx in VOCALOID6, starting VOCALOID6 first when it is not running; without path it only starts
    VOCALOID6. reload=true instead re-reads the open project from disk: do this after editing that project's .vpr with
    path= tools and before export_wav, or VOCALOID6 keeps the old version and may save over the edits. Opening refuses
    when VOCALOID6 has unsaved changes unless force=true; reload always discards changes made in VOCALOID6 since its
    last save, so it needs force=true (save_project first to keep them). Use new_project to create a file. Drives the
    VOCALOID6 window.
    Returns {launched} (started), {opened} (path) or {reverted}, with any dialogs VOCALOID6 showed.
    / .vpr または .vsqx を VOCALOID6 で開きます（未起動なら起動。path なしは起動のみ）。reload=true は開いている
    プロジェクトを読み直します（path= で .vpr を編集した後や export_wav の前に）。未保存の変更があれば force=true で
    ない限り中止します。reload は VOCALOID6 で最後の保存以降の変更を必ず破棄するため force=true が必要です。"""
    if reload:
        if path:
            raise VocaloidError("Give path or reload=true, not both", "path と reload=true は同時に指定できません")
        if not force:  # Revert always confirms and the server cannot see whether VOCALOID6 has unsaved edits
            raise VocaloidError(
                "reload=true discards any changes made in VOCALOID6 since its last save: call save_project first to keep "
                "them, then pass force=true",
                "reload=true は VOCALOID6 で最後の保存以降の変更を破棄します。残すなら先に save_project を呼び、force=true を指定してください")
        return ui.run(ui.revert)
    out = ui.run(ui.open_project, path, force) if path and app.processes() else app.launch(path)
    if path and path.lower().endswith(".vpr"):
        live.remember(path)
    return out


@_tool("Close VOCALOID6", destructive=True, idempotent=True)
def close_vocaloid(
    force: Annotated[bool, Field(description="Close even with unsaved changes, discarding them. / 未保存の変更を破棄して"
                                 "終了する")] = False,
) -> dict:
    """Quit VOCALOID6. Refuses when the open project has unsaved changes unless force=true, which discards them (call
    save_project first to keep them). Does nothing if VOCALOID6 is not running. Returns {closed, pids} or
    {closed: false, message}. / VOCALOID6 を終了します。未保存の変更があれば force=true でない限り中止します
    （true で破棄。残すなら先に save_project）。"""
    return app.close(force)


# ======================= project =======================

@_tool("New project", destructive=True)
def new_project(
    path: Annotated[str, Field(description="New .vpr file, e.g. C:/songs/demo.vpr. / 作成する .vpr ファイル")],
    title: Annotated[str | None, Field(description="Project title; default the file name. / タイトル（既定はファイル名）")] = None,
    bpm: Annotated[float, Field(description="Starting tempo, 20..300 BPM. / 開始テンポ（20〜300）")] = 120,
    numer: Annotated[int, Field(description="Time signature numerator, e.g. 3 for 3/4. / 拍子の分子")] = 4,
    denom: Annotated[int, Field(description="Time signature denominator: 1, 2, 4, 8, 16 or 32. / 拍子の分母")] = 4,
    open_in_vocaloid: Annotated[bool, Field(description="Then open it in VOCALOID6. / 作成後に VOCALOID6 で開く")] = False,
    overwrite: Overwrite = False,
    force: Annotated[bool, Field(description="With open_in_vocaloid: discard unsaved changes in VOCALOID6. / VOCALOID6 の"
                                 "未保存の変更を破棄")] = False,
) -> dict:
    """Create an empty .vpr project file with a tempo and time signature but no tracks (add them with add_track).
    Works with VOCALOID6 closed. open_in_vocaloid=true then opens it in VOCALOID6 (as open_project). Refuses to replace
    an existing file unless overwrite=true, and only ever writes a .vpr. Returns {path, summary} (summary as in
    get_project) and opened when opened. / 空の .vpr を作成します（トラックは add_track で追加）。VOCALOID6 は閉じた
    ままで可。open_in_vocaloid=true で VOCALOID6 で開きます。既存ファイルは overwrite=true でのみ置き換えます。"""
    path = os.path.abspath(path)
    if not path.lower().endswith(".vpr"):  # checked before the delete below: overwrite must never remove another kind of file
        raise VocaloidError(f"Project path must end with .vpr: {path}", f"プロジェクトのパスは .vpr で終わる必要があります: {path}")
    if os.path.exists(path) and not overwrite:
        raise VocaloidError(f"{path} exists; pass overwrite=true to replace it", f"{path} は既に存在します。置き換えるなら overwrite=true")
    if os.path.exists(path):
        os.remove(path)
    seq = vpr.new(title or os.path.splitext(os.path.basename(path))[0], bpm, numer, denom)
    vpr.save(path, seq)
    out = {"path": path, "summary": vpr.summary(seq)}
    if open_in_vocaloid:
        out["opened"] = ui.run(ui.open_project, path, force)
        live.remember(path)
    return out


@_tool("Save project", destructive=True, idempotent=True)
def save_project(
    path: Annotated[str | None, Field(description="Save As to this .vpr instead, e.g. C:/songs/take2.vpr. / 名前を付けて"
                                      "保存する .vpr")] = None,
) -> dict:
    """Save the project open in VOCALOID6 (File > Save); with a .vpr path, Save As there, and later live edits go to that
    file. Not needed after path= edits, which write their file themselves. Drives the VOCALOID6 window. Returns
    {saved}. / VOCALOID6 で開いているプロジェクトを保存します。path を渡すと名前を付けて保存します（以後のライブ編集は
    そのファイルに）。path= の編集は自分でファイルを書くので不要です。"""
    if path:
        out = ui.run(ui.save_as, path)
        live.remember(path)
        return out
    return ui.run(ui.save)


@_tool("Project summary", read_only=True)
def get_project(path: FilePath = None) -> dict:
    """Summarize a project: tempo changes, time signatures, file version, and every track with its type, name,
    mute/solo, volume, pan and parts (position, duration, singer, style, language, note count, curves in use). Use it
    to find track and part indexes; use list_notes for the notes themselves. Read-only. Returns {path, tempo,
    time_signatures, tracks, ...}. / プロジェクトの概要（テンポ・拍子・トラック・パート・歌手・スタイル・音符数・
    使用中のカーブ）。番号の確認に使います。音符そのものは list_notes で（読み取りのみ）。"""
    if path:
        return {"path": os.path.abspath(path), **vpr.summary(vpr.load(path))}
    summary, p = ui.run(live.read, vpr.summary)
    return {"path": p, **summary}


@_tool("Undo or redo", destructive=True)
def undo(
    redo: Annotated[bool, Field(description="Redo the last undone edit instead of undoing. / 取り消しではなくやり直す")] = False,
) -> dict:
    """Undo the last live edit these tools made to the project open in VOCALOID6 (each live tool call is one step);
    redo=true re-applies the last undone one. Restores the saved .vpr snapshot and reloads it in VOCALOID6, so changes
    made by hand in VOCALOID6 since that edit are lost. path= file edits have no undo. Returns {path, undo: true} or
    {path, redo: true}. / これらのツールによる直前のライブ編集を取り消します（redo=true でやり直し）。保存した
    スナップショットを読み込むため、その後に手で行った変更は失われます。path= の編集は対象外です。"""
    return ui.run(live.redo if redo else live.undo)


# ======================= tempo & time =======================

@_tool("Set or remove tempo", destructive=True, idempotent=True)
def set_tempo(
    bpm: Annotated[float | None, Field(description="Tempo, 20..300 BPM (required unless remove). / テンポ（20〜300）")] = None,
    position: Annotated[int, Field(description="Tick of the change; 0 = the song's starting tempo (480 ticks = quarter "
                                   "note). / 変更位置のティック（0 = 曲の最初）")] = 0,
    remove: Annotated[bool, Field(description="Delete the tempo change at position instead. / その位置のテンポ変更を削除")] = False,
    path: FilePath = None,
) -> dict:
    """Set the tempo at a tick, replacing any change already there; position 0 sets the starting tempo. remove=true
    deletes the change at position instead (the one at tick 0 stays). Use set_time_signature for the meter. Returns
    {mode, path} (mode "file" or "live"). / 指定ティックのテンポを設定します（0 = 曲の最初）。remove=true でその位置の
    テンポ変更を削除します（ティック 0 は削除不可）。"""
    if remove:
        return _do(path, lambda s: vpr.remove_tempo(s, position))
    if bpm is None:
        raise VocaloidError("Give bpm (or remove=true)", "bpm を指定してください（削除なら remove=true）")
    return _do(path, lambda s: vpr.set_tempo(s, bpm, position))


@_tool("Set or remove time signature", destructive=True, idempotent=True)
def set_time_signature(
    numer: Annotated[int | None, Field(description="Beats per bar 1..32, e.g. 3 for 3/4 (required unless remove). / 拍子の分子")] = None,
    denom: Annotated[int | None, Field(description="Beat unit: 1, 2, 4, 8, 16 or 32 (required unless remove). / 拍子の分母")] = None,
    bar: Annotated[int, Field(description="Bar where it starts, counting from 0. / 開始小節（0 から）")] = 0,
    remove: Annotated[bool, Field(description="Delete the time signature change at bar instead. / その小節の拍子変更を削除")] = False,
    path: FilePath = None,
) -> dict:
    """Set the time signature (e.g. 3/4, 6/8) from a bar, replacing any change at that bar; bar 0 sets the song's meter.
    remove=true deletes the change at bar instead (bar 0 stays). Bars after a change follow it, including
    edit_part(fit=true). Use set_tempo for speed. Returns {mode, path}. / 指定小節（0 から）からの拍子を設定します。
    remove=true でその小節の拍子変更を削除します（小節 0 は削除不可）。"""
    if remove:
        return _do(path, lambda s: vpr.remove_time_signature(s, bar))
    if numer is None or denom is None:
        raise VocaloidError("Give numer and denom (or remove=true)", "numer と denom を指定してください（削除なら remove=true）")
    return _do(path, lambda s: vpr.set_time_signature(s, bar, numer, denom))


# ======================= voicebanks =======================

@_tool("List voicebanks", read_only=True)
def list_voicebanks(
    kind: Annotated[str | None, Field(description="Only ai (VOCALOID6 AI banks) or classic "
                                                           "(VOCALOID3/4/5 banks). / 種類で絞り込み")] = None,
    voice: Annotated[str | None, Field(description="Look up one bank by name or comp ID, as add_track matches it. / 名前"
                                       "または comp ID で1つ検索")] = None,
) -> list[dict]:
    """List installed VOCALOID3-6 voicebanks: name, comp_id, kind (ai = VOCALOID6 AI bank on a VOCALOID:AI track,
    several languages; classic = VOCALOID3/4/5 bank on a VOCALOID track, one language), era, languages, track_type.
    voice=... returns just the bank that name or comp ID resolves to (an error if none). Use list_styles for style
    presets. Read-only; VOCALOID6 may be closed. Returns a list. / インストール済みの VOCALOID3〜6 音源の一覧（名前・
    comp_id・種類・世代・言語・トラック種別）。voice で1つを検索します（読み取りのみ）。"""
    _choice("kind", kind, ("ai", "classic"))
    if voice:
        if kind:
            raise VocaloidError("Give kind or voice, not both", "kind と voice は同時に指定できません")
        return [voicebanks.find(voice)]
    return voicebanks.list_voicebanks(kind)


@_tool("List style presets", read_only=True)
def list_styles(
    filter: Annotated[str | None, Field(description="Keep presets whose name contains this text, e.g. Soft. / 名前に"
                                        "含まれる文字で絞り込み")] = None,
) -> list[dict]:
    """List VOCALOID6 style presets (shipped and user-made) with id, name, vendor and tags. Apply one with
    edit_part(style=...); get_project shows each part's current style. Use
    list_voicebanks for singers. Read-only. Returns a list. / VOCALOID6 のスタイルプリセット一覧。適用は
    edit_part(style=...) で行います（読み取りのみ）。"""
    return voicebanks.list_styles(filter)


# ======================= tracks & parts =======================

@_tool("Add track")
def add_track(
    voice: Annotated[str, Field(description="Voicebank name or comp ID from list_voicebanks. / 音源の名前または comp ID")],
    name: Annotated[str | None, Field(description="Track name; default the voice. / トラック名")] = None,
    language: Language = None,
    part_position: Annotated[int, Field(description="Absolute start tick of the empty part (1920 = one 4/4 bar). / 空の"
                                        "パートの開始ティック（絶対位置）")] = 0,
    part_duration: Annotated[int, Field(description="Length of the empty part in ticks. / 空のパートの長さ（ティック）")] = 1920,
    path: FilePath = None,
) -> dict:
    """Add a singing track for a voicebank, with one empty part: a VOCALOID:AI track for an AI bank, a VOCALOID track
    for a classic one (chosen automatically). language picks the AI voice's language; it is refused if the bank does
    not sing it. Use add_part for another part on an existing track, then add_melody or add_notes for notes. Returns
    {result: {track, part: 0}, mode, path}. / 音源のトラックを追加し、空のパートを1つ作ります（AI 音源は VOCALOID:AI、
    旧世代は VOCALOID トラック）。language は AI 音源の言語です。"""
    bank = voicebanks.find(voice)
    return _do(path, lambda s: {"track": vpr.add_track(s, bank, name, language, part_position, part_duration), "part": 0})


@_tool("Edit or remove track", destructive=True)
def edit_track(
    track: TrackIdx,
    name: Annotated[str | None, Field(description="New track name. / 新しいトラック名")] = None,
    mute: Annotated[bool | None, Field(description="Mute on or off. / ミュート")] = None,
    solo: Annotated[bool | None, Field(description="Solo on or off. / ソロ")] = None,
    volume: Annotated[int | None, Field(description="Volume in dB x10, e.g. -30 = -3 dB, 0 = unity. / 音量（dB×10）")] = None,
    pan: Annotated[int | None, Field(description="Pan -64 (left) .. 64 (right), 0 = center. / パン（-64〜64）")] = None,
    voice: Annotated[str | None, Field(description="New singer for every part: voicebank name or comp ID. / 全パートの"
                                       "新しい歌手")] = None,
    language: Language = None,
    remove: Annotated[bool, Field(description="Delete the track and everything on it instead; no other fields. / "
                                  "トラックを削除")] = False,
    path: FilePath = None,
) -> dict:
    """Change a track: rename, mute, solo, volume, pan, or the singer of every part (voice). Changing voice without
    language keeps each note's language and phonemes (VOCALOID6 does not convert them); pass language to reset them.
    remove=true deletes the track with all its parts instead (later track indexes shift down). Only the fields given
    change. Returns {result: the track's summary as in get_project} or {result: null} after remove.
    / トラック名・ミュート・ソロ・音量・パン・全パートの歌手を変更します。remove=true でトラックを削除します
    （後ろのトラック番号は1つ繰り上がります）。"""
    if remove:
        if any(v is not None for v in (name, mute, solo, volume, pan, voice, language)):
            raise VocaloidError("remove=true takes no other changes", "remove=true と他の変更は同時に指定できません")
        return _do(path, lambda s: vpr.remove_track(s, track))
    bank = voicebanks.find(voice) if voice else None

    def fn(s):
        vpr.set_track(s, track, name, mute, solo, volume, pan)
        if bank:
            vpr.set_voice(s, track, bank, language)
        return vpr.summary(s)["tracks"][track]
    return _do(path, fn)


@_tool("Add part")
def add_part(
    track: TrackIdx,
    position: Annotated[int, Field(description="Absolute start tick (1920 = one 4/4 bar). / 開始ティック（絶対位置）")],
    duration: Annotated[int, Field(description="Length in ticks; notes added later grow it. / 長さ（ティック）")] = 1920,
    name: Annotated[str | None, Field(description="Part name; default the track's. / パート名")] = None,
    voice: Annotated[str | None, Field(description="Singer for this part only; default the track's. / このパートだけの歌手")] = None,
    language: Language = None,
    path: FilePath = None,
) -> dict:
    """Add an empty part to an existing track at an absolute tick. It uses the track's singer unless voice is given.
    Use add_track for a new track; fill the part with add_melody or add_notes. Returns {result: {part}} with the new
    part's index (parts are kept in position order). / 既存のトラックに空のパートを追加します（絶対位置）。voice を
    省くとトラックの歌手を使います。"""
    bank = voicebanks.find(voice) if voice else None
    return _do(path, lambda s: {"part": vpr.add_part(s, track, position, duration, name, bank, language)})


@_tool("Edit, fit or remove part", destructive=True)
def edit_part(
    track: TrackIdx,
    part: PartIdx,
    position: Annotated[int | None, Field(description="New absolute start tick; its notes move with it. / 新しい開始"
                                          "ティック")] = None,
    duration: Annotated[int | None, Field(description="New length in ticks. / 新しい長さ")] = None,
    name: Annotated[str | None, Field(description="New part name. / 新しいパート名")] = None,
    fit: Annotated[bool, Field(description="Then make it end on the first bar line after its last note. / 最後の音符の次の"
                               "小節線までに合わせる")] = False,
    remove: Annotated[bool, Field(description="Delete the part and its notes instead; no other fields. / パートを削除")] = False,
    style: Annotated[str | None, Field(description="Apply a style preset by name or id from list_styles: its voice "
                                       "color, singing skill, robot voice, breath and audio effects. / スタイル"
                                       "プリセットを適用")] = None,
    path: FilePath = None,
) -> dict:
    """Move, resize, rename or restyle a part. fit=true sets its length so it ends on the first bar line after its last note,
    following time signature changes (tidy up after adding notes). remove=true deletes the part and its notes instead
    (later part indexes shift down). Use add_part for a new part. Returns {result: {name, position, duration}}, or
    {result: null} after remove. / パートの移動・長さ変更・名前変更。fit=true で最後の音符の次の小節線までに合わせ、
    remove=true でパートを削除します。"""
    if remove:
        if any(v is not None for v in (position, duration, name, style)) or fit:
            raise VocaloidError("remove=true takes no other changes", "remove=true と他の変更は同時に指定できません")
        return _do(path, lambda s: vpr.remove_part(s, track, part))
    if fit and duration is not None:
        raise VocaloidError("Give duration or fit=true, not both", "duration と fit=true は同時に指定できません")

    preset = voicebanks.load_style(style) if style else None

    def fn(s):
        p = vpr.edit_part(s, track, part, position, duration, name, fit)
        out = {}
        if preset and not vpr.apply_style(s, track, part, preset)["audio_effects"]:
            out["warning"] = ("This style's audio effects are unknown, so the part keeps its own; apply it in the "
                              "Part Inspector for those. / このスタイルのオーディオエフェクトは不明なため、パートの"
                              "エフェクトはそのままです。必要ならパートインスペクターで適用してください。")
        return {"name": p["name"], "position": p["pos"], "duration": p["duration"], "style": p.get("styleName"), **out}
    return _do(path, fn)


# ======================= notes & lyrics =======================

@_tool("List notes", read_only=True)
def list_notes(
    track: TrackIdx,
    part: PartIdx,
    start: Annotated[int, Field(description="First note index to return. / 最初の音符番号")] = 0,
    count: Annotated[int | None, Field(description="How many notes; default all from start. / 返す音符の数")] = None,
    path: FilePath = None,
) -> list[dict]:
    """List a part's notes in position order: index, position (ticks from the part start), duration, MIDI pitch and
    note name, lyric, phoneme (null until VOCALOID6 has loaded the project), protected, language, velocity, vibrato,
    AI settings and timing. start and count page through long parts. Use get_project for the part overview.
    Read-only. Returns a list. / パートの音符一覧（位置順。歌詞・発音記号（null は未計算）・言語・ビブラートなど）。
    start と count で分割して読めます（読み取りのみ）。"""
    return _get(path, lambda s: vpr.list_notes(s, track, part, start, count))


@_tool("Add notes")
def add_notes(
    track: TrackIdx,
    part: PartIdx,
    notes: Annotated[list[NoteIn], Field(description="Notes to add, each {position, duration, tone, lyric, ...}. / "
                                         "追加する音符")],
    language: Language = None,
    path: FilePath = None,
) -> dict:
    """Add notes given one by one, with exact positions (ticks relative to the part; 480 = quarter note), pitch, lyric
    and optional phoneme, velocity and language. For a melody written as text with its lyrics, add_melody is shorter.
    The part grows to the next bar line if notes pass its end. Returns {result: {indexes}} (the new notes' indexes in
    position order). / 音符を1つずつ追加します（位置はパート相対、パートは自動で伸びます）。テキストのメロディなら
    add_melody が簡単です。"""
    payload = [n.model_dump() for n in notes]
    return _do(path, lambda s: {"indexes": vpr.add_notes(s, track, part, payload, language)})


@_tool("Edit notes", destructive=True, idempotent=True)
def edit_notes(
    track: TrackIdx,
    part: PartIdx,
    edits: Annotated[list[NoteEdit], Field(description="One entry per note: index plus only the fields to change. / "
                                           "音符ごとに index と変更する項目")],
    path: FilePath = None,
) -> dict:
    """Change existing notes by index: position, length, pitch, lyric, phoneme, velocity, language, manual vibrato, AI
    vibrato and expression settings, or phoneme timing. Only the fields given change; a new lyric makes the phoneme
    automatic again. Use assign_lyrics to relyric many notes from text, delete_notes to remove notes. Returns {mode,
    path}. / 番号で指定した音符の位置・長さ・音高・歌詞・発音記号・ベロシティ・言語・ビブラート・AI 設定・発音
    タイミングを変更します。指定した項目だけが変わります。"""
    payload = [e.model_dump(exclude_none=True) for e in edits]
    return _do(path, lambda s: vpr.edit_notes(s, track, part, payload))


@_tool("Delete notes", destructive=True)
def delete_notes(
    track: TrackIdx,
    part: PartIdx,
    indexes: Annotated[list[int], Field(description="Note indexes from list_notes, e.g. [3, 4]. / 削除する音符番号")],
    path: FilePath = None,
) -> dict:
    """Delete notes by index; the remaining notes are renumbered in position order. Use edit_notes to change notes
    instead, or edit_part(remove=true) to delete a whole part. Returns {result: {deleted}} (count).
    / 番号で指定した音符を削除します（残りは位置順に番号が振り直されます）。"""
    return _do(path, lambda s: {"deleted": vpr.delete_notes(s, track, part, indexes)})


@_tool("Assign lyrics", destructive=True, idempotent=True)
def assign_lyrics(
    track: TrackIdx,
    part: PartIdx,
    text: Annotated[str | None, Field(description="Lyric text to split one syllable per note, e.g. 'hel-lo world' or "
                                      "'さくら'. / 1音符1音節に分割する歌詞")] = None,
    lyrics: Annotated[list[str] | None, Field(description="Ready lyrics, one per note, instead of text. / 1音符ずつの"
                                              "歌詞リスト")] = None,
    start: Annotated[int, Field(description="Index of the first note to get a lyric. / 最初の音符番号")] = 0,
    language: LyricLanguage = "auto",
    path: FilePath = None,
) -> dict:
    """Put lyrics on notes that already exist, one per note from note `start` on. text is split by the language rules
    (Japanese one mora, English/Spanish hyphenated syllables, Chinese/Korean one syllable); lyrics passes a ready list.
    Give exactly one. Preview a split with split_lyrics; add notes and lyrics together with add_melody. Returns
    {result: {assigned, lyrics}} and warnings for unhyphenated multi-syllable words. / 既存の音符（start 番から）に
    歌詞を付けます。text は1音符1音節に分割、または lyrics にリストで渡します（どちらか一方）。"""
    if (text is None) == (lyrics is None):
        raise VocaloidError("Give either text or lyrics", "text か lyrics のどちらか一方を指定してください")
    warnings, lang = [], None if language == "auto" else language
    if text is not None:
        lyrics, warnings, lang = _split(text, language)
    out = _do(path, lambda s: {"assigned": vpr.assign_lyrics(s, track, part, lyrics, start, lang), "lyrics": lyrics})
    if warnings:
        out["warnings"] = warnings
    return out


@_tool("Add melody with lyrics")
def add_melody(
    track: TrackIdx,
    part: PartIdx,
    melody: Annotated[str, Field(description="Pitch:length tokens, length in quarter-note beats (default 1; 1/2 or 1.5 "
                                 "work), r = rest, e.g. 'A4:1 A4:1 B4:2 r:1 C5:1/2'. / 音名:長さ（四分音符単位、r = 休符）")],
    lyrics: Annotated[str | None, Field(description="Lyric text, split one syllable per sounding note; must match the "
                                        "note count. / 歌詞（音符数と一致させる）")] = None,
    language: LyricLanguage = "auto",
    start: Annotated[int | None, Field(description="Start tick relative to the part; default the end of its last note. / "
                                       "開始ティック（既定は最後の音符の後）")] = None,
    path: FilePath = None,
) -> dict:
    """Add a melody and its lyrics in one call, written as text. Lyrics are split as in split_lyrics, one per sounding
    note (rests get none); a count mismatch is an error that shows both counts. Use add_notes for exact per-note
    control, assign_lyrics to relyric existing notes. The part grows to fit. Returns {result: {indexes, lyrics}} and
    warnings. / メロディと歌詞を一度に追加します（長さは四分音符単位、r = 休符）。歌詞は1音符1音節に分割し、音符数と
    一致させてください。"""
    tokens, warnings, lang = (None, [], None)
    if lyrics:
        tokens, warnings, lang = _split(lyrics, language)
    out = _do(path, lambda s: {"indexes": vpr.add_melody(s, track, part, melody, tokens, start, lang), "lyrics": tokens})
    if warnings:
        out["warnings"] = warnings
    return out


@_tool("Preview lyric split", read_only=True)
def split_lyrics(
    text: Annotated[str, Field(description="Lyric text, e.g. 'Hel-lo, beau-ti-ful world' or 'きゃりーぱみゅぱみゅ'. / 歌詞")],
    language: LyricLanguage = "auto",
) -> dict:
    """Preview how text splits into one lyric per note, without touching any project: Japanese one mora (ー becomes
    '-'), English/Spanish one hyphenated syllable ('hel-lo' -> 'hel-', 'lo'), Chinese/Korean one syllable. Use it to
    count the notes a line needs before add_melody or assign_lyrics. Read-only. Returns {lyrics, count, language,
    warnings} (warnings flag multi-syllable words without hyphens). / テキストが1音符ずつの歌詞にどう分かれるかを
    確認します（プロジェクトは変更しません）。"""
    tokens, warnings, lang = lyric_text.split_lyrics(text, language)
    return {"lyrics": tokens, "count": len(tokens), "language": lang, "warnings": warnings}


# ======================= curves =======================

_CURVE = Annotated[str, Field(description="Curve name or short name, e.g. dynamics (DYN), pitchBend (PIT), expression. "
                              "/ カーブ名（略称可）")]


@_tool("Read curve", read_only=True)
def get_curve(track: TrackIdx, part: PartIdx, curve: _CURVE, path: FilePath = None) -> dict:
    """Read one part curve: its canonical name, value range, default and points [[tick, value], ...] relative to the
    part. Curve names are listed in set_curve. Read-only. Returns {name, range, default, points}.
    / パートのカーブの名前・範囲・既定値・点（パート相対）を返します（読み取りのみ）。"""
    return _get(path, lambda s: vpr.get_curve(s, track, part, curve))


@_tool("Write or clear curve", destructive=True, idempotent=True)
def set_curve(
    track: TrackIdx,
    part: PartIdx,
    curve: _CURVE,
    points: Annotated[list[list[int]] | None, Field(description="[[tick, value], ...] relative to the part, e.g. [[0, 100], "
                                                    "[960, 40]]. / 点のリスト")] = None,
    clear: Annotated[bool, Field(description="First remove existing points (all, or start..end). / 先に既存の点を削除")] = False,
    start: Annotated[int | None, Field(description="With clear: first tick to clear. / 削除範囲の開始")] = None,
    end: Annotated[int | None, Field(description="With clear: last tick to clear. / 削除範囲の終わり")] = None,
    path: FilePath = None,
) -> dict:
    """Write or clear a part curve. points replace the curve between the first and last point given; clear=true first
    removes points (all, or start..end), and alone only clears. VOCALOID:AI tracks: dynamics, pitchBend,
    pitchBendSens, expression (0..100), air (-100..100), character (-64..63). VOCALOID tracks: dynamics, pitchBend,
    pitchBendSens, breathiness, brightness, clearness, portamento, growl, xSynth, character, air, exciter (short names
    DYN, PIT, PBS, EXP, BRE, BRI, CLE, POR, GWL, XSY, GEN/CHA, AIR, EXC). A lane the track type ignores is refused.
    Read with get_curve. Returns {result: {removed, points}}. / パートのカーブを書きます（points の最初と最後の間を
    置き換え）。clear=true で先に点を削除します（points なしなら削除のみ）。"""
    if not clear and (start is not None or end is not None):
        raise VocaloidError("start and end only apply with clear=true", "start と end は clear=true のときだけ使えます")

    def fn(s):
        out = {}
        if clear:
            out["removed"] = vpr.clear_curve(s, track, part, curve, start, end)
        if points or not clear:
            out["points"] = vpr.set_curve(s, track, part, curve, [tuple(p) for p in points or []])
        return out
    return _do(path, fn)


# ======================= playback, export, import =======================

@_tool("Play or stop", idempotent=True)
def playback(
    action: Annotated[str, Field(description="play starts playback, stop stops it. / play で再生、"
                                                     "stop で停止")],
) -> dict:
    """Start or stop playback of the project open in VOCALOID6, from its playhead, so the user can listen. Use
    export_wav to render audio to a file. Clicks VOCALOID6's transport buttons, bringing it to the front. Returns
    {playing}. / VOCALOID6 で再生を開始・停止します（試聴用。ファイルへの書き出しは export_wav）。"""
    _choice("action", action, ("play", "stop"))
    return ui.run(ui.play if action == "play" else ui.stop)


@_tool("Render WAV", destructive=True, idempotent=True)
def export_wav(
    output: Annotated[str, Field(description=".wav file to write, e.g. C:/songs/mix.wav; replaced if it exists. / 書き出す"
                                 " .wav")],
    tracks: Annotated[list[int] | None, Field(description="Render only these track indexes (a stem); default the whole "
                                              "mix. / このトラックだけを書き出す（ステム）")] = None,
    bypass_effects: Annotated[bool, Field(description="Render without effects. / エフェクトなしで書き出す")] = False,
    bit_depth: Annotated[int | None, Field(description="16, 24 or 32; VOCALOID6 remembers it; default keep. / ビット深度")] = None,
    timeout_seconds: Annotated[int, Field(description="Give up after this many seconds. / タイムアウト（秒）")] = 600,
) -> dict:
    """Render the project open in VOCALOID6 to a WAV file (Audio Mixdown, main mix); long songs take a while.
    tracks=[...] renders only those tracks: the others are muted for the export, then mute and solo are restored. After
    path= edits, call open_project(reload=true, force=true) first. Use export_project for MIDI, VSQX or TuneLab files, playback
    to just listen. Drives the VOCALOID6 window. Returns {wav, bytes, seconds, bit_depth?, tracks?}.
    / 開いているプロジェクトを WAV に書き出します（時間がかかることがあります）。tracks=[...] でそのトラックだけ
    （ステム）。path= で編集した後は先に open_project(reload=true, force=true)。"""
    if tracks:
        return ui.run(live.export_tracks, output, tracks, bypass_effects, timeout_seconds, bit_depth,
                      timeout=timeout_seconds + 120)
    return ui.run(ui.export_wav, output, bypass_effects, timeout_seconds, bit_depth, timeout=timeout_seconds + 60)


@_tool("Export MIDI, VSQX or TuneLab", destructive=True)
def export_project(
    output: Annotated[str, Field(description="File to write; its extension picks the format: .mid, .vsqx or .tlp. / "
                                 "書き出すファイル（拡張子で形式を選択）")],
    path: FilePath = None,
    version: Annotated[int, Field(description=".vsqx only: 4 = VOCALOID4 editor, 3 = VOCALOID3. / VSQX の版（4 か 3）")] = 4,
    tracks: Annotated[list[int] | None, Field(description=".tlp only: export just these track indexes. / .tlp のみ: "
                                              "書き出すトラック")] = None,
    overwrite: Overwrite = False,
) -> dict:
    """Export the project to another format, picked by the output extension. .mid: standard MIDI file with lyrics, via
    VOCALOID6 (open project only, no path). .vsqx: VOCALOID4/3 editor project, classic tracks only, shifted by one
    pre-measure bar. .tlp: TuneLab project, one-way (tune there; never re-export over a tuned file); singing needs a
    separately installed VOCALOID6 voice extension for TuneLab; part effects are not carried, only style names. Use
    export_wav for audio. Returns {midi|vsqx|tlp, ...} with warnings (and dropped for .tlp).
    / 拡張子で形式を選んで書き出します（.mid は VOCALOID6 で開いているプロジェクトのみ、.vsqx は VOCALOID3/4 用で
    VOCALOID トラックのみ、.tlp は TuneLab 用で一方向）。既存ファイルは overwrite=true でのみ置き換えます。"""
    output = os.path.abspath(output)
    ext = os.path.splitext(output)[1].lower()
    if ext not in (".mid", ".midi", ".vsqx", ".tlp"):  # caller text is written: never under another file type
        raise VocaloidError("Output must end in .mid, .vsqx or .tlp", "出力ファイルは .mid・.vsqx・.tlp のいずれかにしてください")
    if os.path.exists(output) and not overwrite:
        raise VocaloidError(f"{output} exists; pass overwrite=true to replace it", f"{output} は既に存在します。置き換えるなら overwrite=true")
    if tracks is not None and ext != ".tlp":
        raise VocaloidError("tracks only applies to .tlp", "tracks は .tlp のときだけ使えます")
    if version != 4 and ext != ".vsqx":
        raise VocaloidError("version only applies to .vsqx", "version は .vsqx のときだけ使えます")
    if ext in (".mid", ".midi"):
        if path:
            raise VocaloidError("MIDI export works on the project open in VOCALOID6: open it with open_project and omit path",
                                "MIDI の書き出しは VOCALOID6 で開いているプロジェクトのみです。open_project で開き、path を省いてください")
        os.makedirs(os.path.dirname(output), exist_ok=True)
        return ui.run(ui.export_midi, output)
    seq = vpr.load(path) if path else ui.run(live.read, lambda s: s)[0]
    if ext == ".vsqx":
        data, warnings = vsqx.export(seq, version)
        os.makedirs(os.path.dirname(output), exist_ok=True)
        with open(output, "wb") as f:
            f.write(data)
        return {"vsqx": output, "version": version, "warnings": warnings}
    doc, dropped, warnings = tlp.convert(seq, tracks)
    os.makedirs(os.path.dirname(output), exist_ok=True)
    with open(output, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False)
    parts = [p for t in doc["tracks"] for p in t["parts"]]
    return {"tlp": output, "tracks": len(doc["tracks"]), "parts": len(parts), "notes": sum(len(p["notes"]) for p in parts),
            "dropped": dropped, "warnings": warnings}


@_tool("Import MIDI", destructive=True)
def import_midi(
    midi_path: Annotated[str, Field(description="Standard MIDI file to import, e.g. C:/songs/melody.mid. / 読み込む MIDI")],
    track_type: Annotated[str, Field(description="ai = VOCALOID:AI tracks, classic = VOCALOID tracks. "
                                                          "/ 作るトラックの種類")] = "ai",
    import_tempo: Annotated[bool, Field(description="Also take the file's tempo. / テンポも読み込む")] = True,
) -> dict:
    """Import a standard MIDI file into the project open in VOCALOID6 as new tracks (File > Import MIDI); MIDI lyric
    events become lyrics. Use add_melody or add_notes to write notes directly, export_project with .mid for the
    reverse. Drives the VOCALOID6 window. Returns {imported, dialogs}. Save afterwards with save_project.
    / MIDI ファイルを VOCALOID6 で開いているプロジェクトに新しいトラックとして読み込みます（歌詞イベントは歌詞に）。"""
    _choice("track_type", track_type, ("ai", "classic"))
    return ui.run(ui.import_midi, midi_path, track_type, import_tempo)


def main() -> None:
    import faulthandler
    import sys
    faulthandler.enable(sys.stderr)  # a native crash in UI Automation prints its stack instead of vanishing
    mcp.run()


if __name__ == "__main__":
    main()
