#!/usr/bin/env python3
"""
音声 → Whisper → word timestamps → LLMセマンティック分割 → SRT (v2)

BudouX文字数分割を廃止し、LLMによるセマンティック分割に移行。
word-level timestampsで単語単位の正確なタイミングを実現。
XMLカット点をハード境界として使用。

使い方:
    # Phase 1: Whisper実行 → words JSON出力（LLM分割用）
    python whisper_to_srt.py input.wav
    python whisper_to_srt.py input.wav --xml timeline.xml

    # Phase 1b: 既存segments.jsonからwords JSON出力（Whisperスキップ）
    python whisper_to_srt.py --from-json segments.json
    python whisper_to_srt.py --from-json segments.json --xml timeline.xml

    # Phase 2: LLM分割結果からSRTを組み立て
    python whisper_to_srt.py --assemble grouped.json -o output.srt
    python whisper_to_srt.py --assemble grouped.json --xml timeline.xml -o output.srt
"""

from __future__ import annotations

import argparse
import bisect
import json
import os
import platform
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

# ── 設定 ──────────────────────────────────────────────────────────────────────
FPS = 29.97

# ── タイミング調整（Premiere Pro向け） ──
PRE_ROLL_MS = 80       # 字幕を発話の少し前に表示（遅れより早い方が自然）
POST_ROLL_MS = 150     # 字幕を発話後も少し長く表示（読む時間確保）
MIN_GAP_MS = 80        # 連続字幕間の最小間隔（≒2フレーム@29.97fps: 切り替え感）
MIN_DURATION_MS = 800  # 字幕の最小表示時間（短すぎて読めないのを防止）

# gap埋め設定（テロップ欠落を完全排除）
MAX_GAP_FILL_MS = 1500  # これ以下のgapは前の字幕を延長して埋める

# カット点スナップ閾値
SNAP_THRESHOLD_S = 0.200  # ±200ms以内のカット点にスナップ

# 置換は長い文字列から先に適用される（部分一致の衝突を防ぐ）
CORRECTIONS: dict[str, str] = {
    # ── AI製品名（複合語を先に） ──
    "Claudeコード": "Claude Code",
    "クロードコード": "Claude Code",
    "チャットジーピーティー": "ChatGPT",
    "チャットGPT": "ChatGPT",
    # ── 画像生成AI（No.769で追加） ──
    "ナノバナナ": "NanoBanana",   # ★ NanoBanana（Gemini画像生成ツール）13回/本
    # ── 動画生成AI（No.769で追加） ──
    "二次ジャーニー": "Midjourney",  # Midjourneyの誤変換（別形）
    "ミッドジャーニー": "Midjourney",  # Midjourneyの誤変換
    "シーダンス": "Seedance",     # Seedance動画生成AI
    "ビデュー": "Vidu",           # Vidu動画生成AI
    "クリング": "Kling",          # Kling動画生成AIの誤変換
    # ── AIエージェント（No.769で追加） ──
    "アンチグラビティ": "Antigravity",  # ★ Antigravity AIエージェント 4回/本
    "ジェンスパーク": "Genspark",  # Genspark AIエージェント
    "コデックス": "Codex",         # ChatGPT Codex
    "コレックス": "Codex",         # ChatGPT Codex（別誤変換）
    "グロック": "Grok",            # ★ xAI Grok 11回/本
    # ── 無料AIツール（No.769で追加） ──
    "フロー": "Flow",              # ★ Flow（無料AI） 12回/本
    # ── 音楽生成AI ──
    "エースミュージック": "Ace Music",  # ★ Ace Music（ローカル音楽生成） 13回/本
    "群れ替えAI": "Mureka AI",    # ★ MurekaAI の誤変換（3回/本）
    "ブレーカーAI": "Mureka AI",  # ★ MurekaAI の別誤変換（2回/本）
    "フリービートAI": "FreeBeatAI",  # FreeBeatAI の誤変換（カタカナ→英字）
    "Snow": "Suno",               # ★ Suno の英語表記誤変換（No.769で4回）
    "スノー": "Suno",             # ★ Suno音楽生成AIの誤変換
    "ユーディオ": "Udio",         # UdioのWhisper誤変換
    "UDEO": "Udio",               # Udioの別誤変換
    "リリア": "Lilia",            # Gemini LiliaのWhisper誤変換（5回/本）
    # ── 動画・画像生成AI ──
    "ベオ3": "Veo 3",             # Google Veo 3の誤変換
    # ── クラウドサービス ──
    "コパイロット": "Copilot",    # Microsoft Copilot
    # ── Claudeモデル名 ──
    "OPAS": "Opus",
    "オーパス": "Opus",
    "SONNET": "Sonnet",
    "ソネット": "Sonnet",
    "HAIKU": "Haiku",
    "ハイク": "Haiku",
    # ── AI製品名（単語） ──
    "クロード": "Claude",
    "ジェミニ": "Gemini",
    "マナス": "Manus",
    "ロバート": "Lovart",
    "カーソル": "Cursor",
    # ── チャンネル固有名詞 ──
    "エヌイチ": "N1",
    "エヌワン": "N1",
    "AI周期カラボ": "AI収益化ラボ",    # ★ チャンネル名の誤変換
    "AI収益化カラボ": "AI収益化ラボ",  # ★ チャンネル名の別誤変換
    # ── サービス名・ブランド名 ──
    "ネットフリックス": "Netflix",
    "ネトフリ": "Netflix",
    "ジーピーティーズ": "GPTs",
    "ジーピーティーエス": "GPTs",
    # ── 口語→書き言葉（文字数削減） ──
    "っていう": "という",          # 4字→3字（No.769ユーザー指示）
    # ── Whisperの一般的な誤変換 ──
    "該注": "外注",
    "v側近性": "即金性",
    "受託": "受託",
}

# フィラー削除パターン（正規表現）
# 否定先読み (?!...) で複合語の誤削除を防止
FILLER_PATTERNS: list[str] = [
    # ── 明確なフィラー（誤検出リスク低） ──
    r'まあ',                         # ほぼ常にフィラー
    r'確かに',                        # 相槌
    r'え[ーえっ]*と',                  # えっと、ええと、えーと
    # ── 複合語保護付きフィラー ──
    r'こう(?![いやしすなだでじゆ])',     # こういう、こうやって、こうした等は保護
    r'ちょっと(?!した)',               # ちょっとしたは保護
    r'もう(?![少一すい終])',            # もう少し、もう一度、もうすぐ等は保護
    r'はい(?![るっり])',               # はいる等は保護
    # 「ね」は削除しない: 「〜ですね」「〜ですよね」等は共感・確認の意味があり
    # チャンネルスタイルでは意図的に残される（No.770分析で確認）
]

# ──────────────────────────────────────────────────────────────────────────────


def snap_to_frame(seconds: float, fps: float = FPS) -> float:
    return round(seconds * fps) / fps


def to_srt_time(seconds: float, fps: float = FPS) -> str:
    t = snap_to_frame(seconds, fps)
    h = int(t // 3600)
    m = int((t % 3600) // 60)
    s = int(t % 60)
    ms = round((t % 1) * 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def _add_number_commas(text: str) -> str:
    """4桁以上の数字にカンマを挿入（1000→1,000、10000→10,000）。"""
    def fmt(m: re.Match) -> str:
        n = m.group(0)
        result = []
        for i, c in enumerate(reversed(n)):
            if i > 0 and i % 3 == 0:
                result.append(",")
            result.append(c)
        return "".join(reversed(result))
    return re.sub(r"\d{4,}(?!つ|本目|回目|年|月|日|番|号|階|枚|個)", fmt, text)


_KANJI_NUM_MAP = {"一": "1", "二": "2", "三": "3", "四": "4", "五": "5",
                  "六": "6", "七": "7", "八": "8", "九": "9"}
_KANJI_COUNTER_PAT = re.compile(
    r"([一二三四五六七八九])(番|個|枚|回|本|台|冊|件|倍|段|列|杯|着|曲|位|種|組)"
)


def _convert_kanji_numbers(text: str) -> str:
    """漢数字（一〜九）＋量詞を算用数字に変換。"""
    return _KANJI_COUNTER_PAT.sub(lambda m: _KANJI_NUM_MAP[m.group(1)] + m.group(2), text)


def apply_corrections(text: str) -> str:
    for wrong in sorted(CORRECTIONS, key=len, reverse=True):
        text = text.replace(wrong, CORRECTIONS[wrong])
    text = _convert_kanji_numbers(text)
    text = _add_number_commas(text)
    return text


def remove_fillers(text: str) -> str:
    for pattern in FILLER_PATTERNS:
        text = re.sub(pattern, "", text)
    text = text.replace("?", "").replace("？", "")
    text = re.sub(r"^[、,\s]+", "", text)
    text = re.sub(r"[、,]{2,}", "、", text)
    return re.sub(r"\s{2,}", " ", text).strip()


# ── Whisper ──────────────────────────────────────────────────────────────────


def run_whisper(audio_path: str) -> list[dict]:
    """Whisperを実行してセグメントリストを返す（word_timestamps含む）。"""
    try:
        from faster_whisper import WhisperModel
    except ImportError:
        print("エラー: faster-whisper が見つかりません。")
        print("インストール: pip install faster-whisper")
        sys.exit(1)

    if platform.system() == "Darwin":
        device, compute_type = "cpu", "int8"
    else:
        device, compute_type = "auto", "auto"

    print(f"Whisper large-v3 を読み込み中... (device={device})")
    model = WhisperModel("large-v3", device=device, compute_type=compute_type)
    print(f"文字起こし中: {audio_path}")

    segments, _ = model.transcribe(
        audio_path,
        language="ja",
        word_timestamps=True,
        vad_filter=True,
        vad_parameters={
            "threshold": 0.35,
            "min_silence_duration_ms": 500,
            "speech_pad_ms": 200,
        },
        beam_size=5,
        best_of=5,
        temperature=0.0,
        condition_on_previous_text=False,
        no_speech_threshold=0.6,
        hallucination_silence_threshold=2.0,
    )

    seg_list = []
    for seg in segments:
        raw_text = apply_corrections(seg.text.strip())
        clean_text = remove_fillers(raw_text)
        if not clean_text:
            continue

        words = []
        if seg.words:
            for w in seg.words:
                word_raw = apply_corrections(w.word.strip())
                word_clean = remove_fillers(word_raw)
                if word_clean:
                    words.append({
                        "word": word_clean,
                        "start": w.start,
                        "end": w.end,
                    })

        seg_list.append({
            "start": seg.start,
            "end": seg.end,
            "text": clean_text,
            "words": words,
        })

    print(f"Whisperセグメント数: {len(seg_list)}")
    return seg_list


# ── XML解析 ──────────────────────────────────────────────────────────────────


def parse_xml_cut_points(xml_path: str) -> tuple[list[float], float]:
    """FCP XMLからV1トラックのカット点を抽出する。"""
    tree = ET.parse(xml_path)
    root = tree.getroot()

    best_seq = None
    best_v1_clips = 0
    best_fps = FPS

    for seq in root.iter("sequence"):
        rate_el = seq.find(".//rate")
        if rate_el is None:
            continue
        tb_el = rate_el.find("timebase")
        ntsc_el = rate_el.find("ntsc")
        if tb_el is None:
            continue
        timebase = int(tb_el.text)
        ntsc = ntsc_el is not None and ntsc_el.text.upper() == "TRUE"
        seq_fps = timebase * 1000 / 1001 if ntsc else float(timebase)

        v_tracks = seq.findall(".//media/video/track")
        if not v_tracks:
            v_tracks = seq.findall(".//video/track")
        v1_clip_count = len(v_tracks[0].findall("clipitem")) if v_tracks else 0

        if v1_clip_count > best_v1_clips:
            best_v1_clips = v1_clip_count
            best_seq = seq
            best_fps = seq_fps

    if best_seq is None:
        print("警告: XMLにsequenceが見つかりません")
        return [], FPS

    video_tracks = best_seq.findall(".//media/video/track")
    if not video_tracks:
        video_tracks = best_seq.findall(".//video/track")

    cut_points: set[float] = set()
    if video_tracks:
        v1 = video_tracks[0]
        for clip in v1.findall("clipitem"):
            start_el = clip.find("start")
            end_el = clip.find("end")
            if start_el is not None and start_el.text and start_el.text != "-1":
                cut_points.add(int(start_el.text) / best_fps)
            if end_el is not None and end_el.text and end_el.text != "-1":
                cut_points.add(int(end_el.text) / best_fps)

    sorted_cuts = sorted(cut_points)
    print(f"XMLカット点: {len(sorted_cuts)}個 (fps={best_fps:.4f})")
    return sorted_cuts, best_fps


def estimate_offset_from_xml(xml_root: ET.Element, fps: float) -> float:
    """XMLのタイムライン構造からWAV→タイムラインのオフセットを算出する。"""
    best_seq = None
    best_clips = 0
    for seq in xml_root.iter("sequence"):
        v_tracks = seq.findall(".//media/video/track")
        if not v_tracks:
            v_tracks = seq.findall(".//video/track")
        n = len(v_tracks[0].findall("clipitem")) if v_tracks else 0
        if n > best_clips:
            best_clips = n
            best_seq = seq

    if best_seq is None:
        return 0.0

    audio_tracks = best_seq.findall(".//media/audio/track")
    if not audio_tracks:
        return 0.0

    a1 = audio_tracks[0]
    first_start = None
    for clip in a1.findall("clipitem"):
        s = clip.findtext("start")
        if s is not None and s != "-1" and int(s) > 0:
            first_start = int(s) / fps
            break

    if first_start is None:
        return 0.0

    print(f"オフセット算出: +{first_start:.3f}秒 "
          f"(タイムライン上の最初のオーディオ開始位置)")
    return first_start


def snap_to_cut_points(
    entries: list[tuple[float, float, str]],
    cut_points: list[float],
    threshold: float = SNAP_THRESHOLD_S,
) -> list[tuple[float, float, str]]:
    """SRTエントリのstart/endを±threshold以内の最近カット点にスナップする。"""
    if not cut_points:
        return entries

    def find_nearest(t: float) -> float | None:
        idx = bisect.bisect_left(cut_points, t)
        best = None
        best_dist = threshold + 1
        for i in (idx - 1, idx):
            if 0 <= i < len(cut_points):
                dist = abs(cut_points[i] - t)
                if dist < best_dist:
                    best_dist = dist
                    best = cut_points[i]
        return best if best_dist <= threshold else None

    result: list[tuple[float, float, str]] = []
    snapped_count = 0
    for s, e, t in entries:
        new_s = find_nearest(s)
        new_e = find_nearest(e)
        if new_s is not None:
            s = new_s
            snapped_count += 1
        if new_e is not None:
            e = new_e
        if e <= s:
            e = s + 1.0 / FPS
        result.append((s, e, t))

    print(f"カット点スナップ: {snapped_count}/{len(entries)}エントリ")
    return result


# ── タイミング調整 ────────────────────────────────────────────────────────────


def refine_timing(
    entries: list[tuple[float, float, str]],
    fps: float = FPS,
) -> list[tuple[float, float, str]]:
    """セグメント間のgapにpre-roll/post-rollを適用する。"""
    if not entries:
        return entries

    pre_roll = PRE_ROLL_MS / 1000.0
    post_roll = POST_ROLL_MS / 1000.0
    min_dur = MIN_DURATION_MS / 1000.0
    max_gap_fill = MAX_GAP_FILL_MS / 1000.0
    gap_threshold = 0.05

    result = list(entries)

    for i in range(len(result)):
        s, e, t = result[i]

        if i > 0:
            prev_end = result[i - 1][1]
            gap_before = s - prev_end
            if gap_before > gap_threshold:
                s = s - min(pre_roll, gap_before * 0.4)
                s = max(0.0, s)

        if i + 1 < len(result):
            next_start = result[i + 1][0]
            gap_after = next_start - e
            if gap_after > gap_threshold:
                if gap_after <= max_gap_fill:
                    e = next_start
                else:
                    e = e + min(post_roll, gap_after * 0.4)
        else:
            e = e + post_roll

        if e - s < min_dur:
            desired = s + min_dur
            if i + 1 < len(result):
                desired = min(desired, result[i + 1][0])
            e = max(e, desired)

        result[i] = (s, e, t)

    # フレームスナップ + 最小1フレーム保証
    frame_dur = 1.0 / fps
    snapped: list[tuple[float, float, str]] = []
    for s, e, t in result:
        ss = snap_to_frame(s, fps)
        se = snap_to_frame(e, fps)
        if se <= ss:
            se = ss + snap_to_frame(frame_dur, fps)
        snapped.append((ss, se, t))

    # フレームスナップ後の重複解消
    for i in range(len(snapped) - 1):
        s_cur, e_cur, t_cur = snapped[i]
        s_next, _, _ = snapped[i + 1]
        if e_cur > s_next:
            snapped[i] = (s_cur, s_next, t_cur)

    # 0ms表示エントリを除去
    snapped = [(s, e, t) for s, e, t in snapped if e > s]

    return snapped


# ── Phase 1: Words JSON出力（LLM分割用） ─────────────────────────────────────


def output_words_json(
    seg_list: list[dict],
    output_path: str,
    xml_path: str | None = None,
) -> None:
    """Whisperセグメントから単語リストJSONを出力する（LLM分割用）。

    単語ごとのtimestampをフラット化し、XMLカット点がある場合は
    各単語に cut_before フラグを付与する。
    """
    # XML解析
    cut_points: list[float] = []
    offset = 0.0
    fps = FPS
    if xml_path:
        tree = ET.parse(xml_path)
        xml_root = tree.getroot()
        cut_points, xml_fps = parse_xml_cut_points(xml_path)
        if cut_points:
            offset = estimate_offset_from_xml(xml_root, xml_fps)
            fps = xml_fps

    # 全単語をフラット化（オフセット適用済み）
    words: list[dict] = []
    word_id = 0
    for seg in seg_list:
        seg_words = seg.get("words", [])
        if not seg_words:
            # word timestampがない場合はセグメント全体を1単語として扱う
            text = apply_corrections(seg["text"])
            if text:
                words.append({
                    "id": word_id,
                    "word": text,
                    "start": round(seg["start"] + offset, 3),
                    "end": round(seg["end"] + offset, 3),
                })
                word_id += 1
            continue

        for w in seg_words:
            word_text = apply_corrections(w["word"])
            if word_text:
                words.append({
                    "id": word_id,
                    "word": word_text,
                    "start": round(w["start"] + offset, 3),
                    "end": round(w["end"] + offset, 3),
                })
                word_id += 1

    # カット点マーキング: 単語間にカット点がある場合 cut_before=true を付与
    if cut_points and words:
        # 音声範囲内のカット点のみ使用
        audio_start = words[0]["start"] - 1.0
        audio_end = words[-1]["end"] + 1.0
        relevant_cuts = [cp for cp in cut_points
                         if audio_start <= cp <= audio_end]

        cut_idx = 0
        for i, word in enumerate(words):
            if i == 0:
                continue
            prev_end = words[i - 1]["end"]
            word_start = word["start"]

            # prev_end以降で最初のカット点を探す
            while cut_idx < len(relevant_cuts) and relevant_cuts[cut_idx] < prev_end - 0.05:
                cut_idx += 1

            if cut_idx < len(relevant_cuts) and relevant_cuts[cut_idx] <= word_start + 0.1:
                word["cut_before"] = True

    # 出力
    output = {
        "metadata": {
            "fps": fps,
            "offset": offset,
            "total_words": len(words),
            "xml": xml_path or None,
        },
        "cut_points": [round(cp, 3) for cp in cut_points] if cut_points else [],
        "words": words,
    }

    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)

    print(f"\n単語JSON出力: {output_path}")
    print(f"  総単語数: {len(words)}")
    if cut_points:
        cut_marked = sum(1 for w in words if w.get("cut_before"))
        print(f"  カット点マーク: {cut_marked}箇所")
        print(f"  オフセット: {offset:+.3f}秒")
    print(f"  fps: {fps}")


# ── Phase 2: SRTアセンブリ（LLM分割結果から） ────────────────────────────────


def assemble_srt(
    grouped_path: str,
    output_path: str,
    fps: float = FPS,
    xml_path: str | None = None,
) -> None:
    """LLMグルーピング結果からSRTを組み立てる。

    grouped.jsonフォーマット:
    [
      {"text": "テロップテキスト", "start": 3.73, "end": 4.55},
      ...
    ]
    """
    with open(grouped_path, encoding="utf-8") as f:
        groups = json.load(f)

    # カット点取得（XMLあり）
    cut_points: list[float] = []
    if xml_path:
        cut_points, xml_fps = parse_xml_cut_points(xml_path)
        if cut_points:
            fps = xml_fps

    # エントリ構築（テキスト修正を安全ネットとして再適用）
    entries: list[tuple[float, float, str]] = []
    for g in groups:
        text = apply_corrections(g["text"])
        if text:
            entries.append((g["start"], g["end"], text))

    if not entries:
        print("エラー: グルーピングデータが空です")
        sys.exit(1)

    # タイミング調整（pre-roll, post-roll, gap fill, min duration, frame snap）
    entries = refine_timing(entries, fps)

    # カット点スナップ（微調整）
    if cut_points:
        entries = snap_to_cut_points(entries, cut_points)

    # Premiere Pro日本語版: UTF-8 BOM + CRLF
    with open(output_path, "w", encoding="utf-8-sig", newline="\r\n") as f:
        for i, (start, end, text) in enumerate(entries, 1):
            f.write(f"{i}\n")
            f.write(f"{to_srt_time(start, fps)} --> {to_srt_time(end, fps)}\n")
            f.write(f"{text}\n\n")

    print(f"\n完了: {output_path}")
    print(f"  エントリ数: {len(entries)}")
    print(f"  fps: {fps}")
    if xml_path:
        print(f"  XMLカット点同期: 有効")


# ── メイン ────────────────────────────────────────────────────────────────────


def main() -> None:
    parser = argparse.ArgumentParser(
        description="音声 → SRT（LLMセマンティック分割・v2）",
        epilog="推奨入力: WAV / 16kHz / モノラル / 16bit",
    )
    parser.add_argument("audio", nargs="?", help="入力音声ファイルのパス（WAV推奨）")
    parser.add_argument("-o", "--output", help="出力ファイルのパス")
    parser.add_argument(
        "--fps", type=float, default=FPS,
        help=f"フレームレート（デフォルト: {FPS}）",
    )
    parser.add_argument(
        "--whisper-only", action="store_true",
        help="Whisperだけ実行してJSONを保存",
    )
    parser.add_argument(
        "--from-json",
        help="既存のsegments.jsonからwords JSONを出力（Whisperスキップ）",
    )
    parser.add_argument(
        "--assemble",
        help="LLMグルーピング結果（grouped.json）からSRTを組み立て",
    )
    parser.add_argument(
        "--xml",
        help="Premiere Pro XMLファイル（カット点同期・オフセット自動算出）",
    )
    args = parser.parse_args()

    # XML存在チェック
    xml_path = None
    if args.xml:
        if not os.path.exists(args.xml):
            print(f"エラー: XMLが見つかりません: {args.xml}")
            sys.exit(1)
        xml_path = args.xml

    # ── Phase 2: SRTアセンブリ ──
    if args.assemble:
        if not os.path.exists(args.assemble):
            print(f"エラー: grouped JSONが見つかりません: {args.assemble}")
            sys.exit(1)
        output_path = args.output or str(
            Path(args.assemble).with_suffix(".srt")
        )
        assemble_srt(args.assemble, output_path, args.fps, xml_path=xml_path)
        return

    # ── Phase 1b: segments.json → words JSON ──
    if args.from_json:
        if not os.path.exists(args.from_json):
            print(f"エラー: JSONが見つかりません: {args.from_json}")
            sys.exit(1)
        with open(args.from_json, encoding="utf-8") as f:
            seg_list = json.load(f)
        output_path = args.output or str(
            Path(args.from_json).parent
            / (Path(args.from_json).stem.replace(".segments", "") + ".words.json")
        )
        output_words_json(seg_list, output_path, xml_path=xml_path)
        return

    # ── Phase 1: Whisper → segments.json + words JSON ──
    if not args.audio:
        parser.print_help()
        sys.exit(1)

    if not os.path.exists(args.audio):
        print(f"エラー: ファイルが見つかりません: {args.audio}")
        sys.exit(1)

    seg_list = run_whisper(args.audio)

    # segments.json保存（キャッシュ・後方互換）
    json_path = str(Path(args.audio).with_suffix(".segments.json"))
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(seg_list, f, ensure_ascii=False, indent=2)
    print(f"セグメント保存: {json_path}")

    if not args.whisper_only:
        # words.json出力（LLM分割用）
        words_path = args.output or str(
            Path(args.audio).with_suffix(".words.json")
        )
        output_words_json(seg_list, words_path, xml_path=xml_path)


if __name__ == "__main__":
    main()
