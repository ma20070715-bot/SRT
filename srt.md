---
description: WAV音声＋Premiere Pro XML からカット点同期SRT字幕を自動生成する。日本語トーク動画のテロップ用。
---

# WAV + XML → SRT 字幕自動生成 (v2)

音声ファイルからWhisperで文字起こしし、LLMが意味の区切りでテロップ分割し、Premiere Pro XMLのカット点に同期させたSRTファイルを出力する。

**v2の変更点**: BudouX文字数分割を廃止し、LLMセマンティック分割に移行。word-level timestampsで単語単位の正確なタイミングを実現。

## セットアップ（初回のみ）

```
~/.claude/commands/srt.md          ← このファイル
~/.claude/scripts/whisper_to_srt.py ← Whisper処理スクリプト
```

```bash
pip3 install faster-whisper --break-system-packages
```

※ budouxは不要になりました（v2でLLMに置き換え）

## 使い方

```
/user:srt /path/to/audio.wav
```

WAVファイルのパスを `$ARGUMENTS` として受け取る。XMLファイルは引数または会話内で渡す。

**入力ファイル:**
- **WAV**（必須）: 音声ファイル。16kHz/モノラル/16bit推奨
- **XML**（推奨）: Premiere Proから「ファイル > 書き出し > Final Cut Pro XML」で出力したXMLファイル。カット点同期に使用

## $ARGUMENTS

## 実行手順

### Step 0: チャンネルパターンの確認

`memory/telop_channel_patterns.md` が存在する場合、読み込んで以下を把握する:
- 固有名詞辞書（Whisper誤認識の修正候補）
- テロップスタイル（文字数・改行・語尾のパターン）

※メモリがない場合はスキップしてデフォルト設定で進める。

### Step 1: ファイル存在確認

`$ARGUMENTS` で渡されたパスの音声ファイルが存在するか確認する。相対パスならカレントディレクトリから解決する。存在しなければエラーを返して終了。

同時に、XMLファイルが引数や会話内で渡されているか確認する。

### Step 2: 既存JSONの確認と実行モード選択

音声ファイルと同じディレクトリに `.segments.json` が既にあるか確認する。

```bash
ls "<音声ファイルの拡張子を.segments.jsonに変えたパス>" 2>/dev/null
```

- **JSONが存在する場合**: ユーザーに「既存のsegments.jsonを使って高速生成しますか？（Whisperスキップ）」と確認する
  - 高速生成 → Step 3b
  - 再実行 → Step 3a
- **JSONが存在しない場合**: Step 3a へ

### Step 3a: Phase 1 — Whisper実行（通常モード）

初回またはWhisper再実行時。5分程度の音声で3〜10分かかる。

```bash
# XMLなし
python3 "$HOME/.claude/scripts/whisper_to_srt.py" "<音声ファイルパス>"

# XML同期あり（推奨）
python3 "$HOME/.claude/scripts/whisper_to_srt.py" "<音声ファイルパス>" --xml "<XMLファイルパス>"
```

- タイムアウト: **600000ms**（10分）を必ず指定すること
- 出力: `.segments.json`（キャッシュ）+ `.words.json`（LLM分割用）
- 初回実行時はWhisperモデル（約3GB）のダウンロードが発生する場合がある

### Step 3b: Phase 1 — 高速モード（Whisperスキップ）

既存のsegments.jsonからwords JSONだけ出力する。数秒で完了。

```bash
# XMLなし
python3 "$HOME/.claude/scripts/whisper_to_srt.py" --from-json "<JSONファイルパス>"

# XML同期あり
python3 "$HOME/.claude/scripts/whisper_to_srt.py" --from-json "<JSONファイルパス>" --xml "<XMLファイルパス>"
```

### Step 3c: LLMセマンティック分割（核心ステップ）

words.jsonを読み込み、単語を意味のまとまりでグルーピングする。
**この処理がv2の核心。BudouXの文字数分割に代わり、LLMが文脈を理解して分割する。**

#### 処理手順

1. words.jsonをRead toolで読み込む
2. 全単語をテキストとして把握し、以下のルールで意味のまとまりにグループ化
3. テキスト修正（固有名詞・同音異義語・表記統一）も同時に実施
4. grouped.jsonとしてWrite toolで同じディレクトリに保存

#### グルーピングの基本思想

**テロップ分割は「文字数の箱詰め」ではなく「意味のセグメンテーション」である。**

各テロップは**単独で読んだ時に意味が通じる単位**にすること。文字数は制約条件であって目的ではない。正しいアプローチは「意味のまとまりで区切り、文字数制約を満たすか確認する」であって、「文字数でバケツを埋めて、パターンマッチで区切る」ではない。

Whisperのword_timestampsは日本語の語境界を正しく分割できない（「でき」「れば」を別wordにする等）。Whisperのword境界を信用してはならず、LLMが意味構造を理解してグルーピングする必要がある。

#### グルーピングルール

**■ ハード制約（絶対守る）**
- `cut_before: true` の単語は必ず**新しいグループの先頭**にする（カット点またぎ禁止）
- 1グループ26文字以上は禁止（強制分割）
- 単語の途中で切らない（ただしWhisperのword境界ではなく、日本語の語境界で判断）

**■ ソフト制約（意味優先で柔軟に）**
- 推奨: 5〜20文字
- 許容: はみ出してもOK。こちらで修正するので意味の区切りを最優先
- 文字数カウントは表示文字数（漢字=1文字、半角英数=1文字）

**■ 分割の基本原則（上ほど重要）**
1. **各テロップが単独で読んで意味が通じること** — 「る人ほど」「ないです」で始まるテロップは不可
2. **「です」「ます」はその文に残す** — 次テロップの頭に「です」を持ち越さない
3. **文頭語は新しいテロップの頭** — 「ぶっちゃけ」「でも」「だから」「つまり」は新テロップの先頭
4. **主語は述語側に残す** — 「なってない人」で切る。「なってない」|「人」で切らない
5. **日本語の語を分断しない** — 漢字+送り仮名(真面目+に)、カタカナ語(ロード+マップ)、動詞活用(でき+れば)は一体

**■ 分割の優先位置（上ほど優先）**
1. 文末（。？！、文の終わり）
2. 接続助詞の直後（が、けど、ので、から、て）
3. 読点（、）の後
4. 主語の後（〜は、〜が）
5. 連用中止（〜し、〜く）

**■ 分割禁止パターン**
- 助詞単独で次グループに送らない（「を」「に」「で」だけにしない）
- 形容詞+名詞を切らない（「大きい市場」「重要なところ」）
- 数字+単位を切らない（「100万円」「2万円」「1番」）
- 連体修飾の途中（「〜という+こと」「〜という+の」）
- て形+補助動詞（「使って+ほしい」「やって+いく」「知って+おく」）
- 「ここら+辺」「する+ため+の」等の複合表現
- 漢字+送り仮名（「真面目に」「置き換わって」「買い揃えて」）
- カタカナ語の途中（「ロードマップ」「フライパン」「コミュニケーション」）

**■ フィラー「ね」の処理**
- 文末の「ですね」「ですよね」は残す（共感・確認の意図的表現）
- **文中のフィラー「ね」は削除する**：「無料特典をね」→「無料特典を」、「別にね」→「別に」、「聞いてね」→「聞いて」
  - 文中フィラー「ね」はテロップで文字数を圧迫し、分割位置を狂わせる
  - 話し言葉の癖であり、テロップとしては不自然

**■ テロップ冒頭の「で」の処理**
- テロップ冒頭の接続詞「で」は削除する：「で市場から見ると」→「市場から見ると」
- 文末の「で」（「変わってないで」の「で」）も同様に削除対象
- 「でも」「です」「では」等の「で」は残す（別の語）

**■ 不要な分割をしない**
- 分ける意味のない短いフレーズ同士は統合する
  - 例: 「というわけで」+「ロードマップ作成会」→「というわけでロードマップ作成会」（文字数OK）

#### テキスト修正（Step 3cと同時に実施）

グルーピングと同時に以下のテキスト修正を行い、修正済みテキストをgrouped.jsonに反映する。

**LLMが行うこと:**
- 固有名詞の修正（メモリの辞書 + スクリプトのCORRECTIONS辞書で対応済みのものに加え、文脈依存のもの）
- 不自然な文章の整形（言い直し・重複表現の整理）
- 同音異義語チェック（起源→機嫌、大量採算→大量生産、機械工→企画、支持→指示 等）
- 表記統一（下記テーブル参照）

**LLMが行わないこと（重要）:**
- 語尾の削除・変更をしない: 「〜ですね」の「ね」、「〜ですよね」の「ね」等は発話者の意図的な表現なので**そのまま残す**
- 内容の要約や省略はしない: Whisperが拾った発話内容は基本的にすべて残す
- 文体の統一はしない: 話者の口調はそのまま維持

**表記統一テーブル（AI収益化ラボch固有）:**

| Whisper出力 | 置換後 | 備考 |
|-------------|--------|------|
| チャンネル | ch | AI収益化ラボchでは略称統一 |
| プレミアプロ / プレミア・プロ | Premiere | 英語表記統一 |
| ライン（サービス名文脈） | LINE | 英語大文字統一 |
| ズーム（サービス名文脈） | zoom | 英語表記統一 |
| ボイスボックス | VOICEVOX | 英語正式名統一 |
| NATN / ナトン | n8n | 英数字混在名の誤認識 |
| エアエージェント | AIエージェント | 発音類似の誤認識 |

**注意**: 表記統一ルールはAI収益化ラボch固有。他チャンネルでは適用しない。

#### 出力形式

同じディレクトリに `.grouped.json` として保存する。

```json
[
  {"text": "皆さんこんにちは", "start": 3.73, "end": 4.55},
  {"text": "AI収益化ラボの河村です", "start": 4.55, "end": 6.20},
  {"text": "今日はですね", "start": 6.20, "end": 7.10}
]
```

- **start** = グループ最初の単語の `start`
- **end** = グループ最後の単語の `end`
- **text** = グループ内の単語を連結（修正済みテキスト）

### Step 3d: Phase 2 — SRTアセンブリ

LLMグルーピング結果からSRTを組み立てる。

```bash
# XMLなし
python3 "$HOME/.claude/scripts/whisper_to_srt.py" --assemble "<grouped.jsonパス>" -o "<SRTファイルパス>"

# XML同期あり（推奨：カット点スナップが適用される）
python3 "$HOME/.claude/scripts/whisper_to_srt.py" --assemble "<grouped.jsonパス>" --xml "<XMLファイルパス>" -o "<SRTファイルパス>"
```

スクリプトが自動で行う処理:
- pre-roll（-80ms）/ post-roll（+150ms）適用
- gap ≤ 1500ms の自動延長（テロップ欠落防止）
- 最小表示時間 800ms 保証
- フレームスナップ（XMLのfpsに合わせる）
- カット点スナップ（±200ms以内の最近カット点に吸着）

### Step 4: 品質チェック（必須）

生成後、以下のPythonコードで品質を自動検証し、結果をユーザーに報告する:

```python
python3 -c "
with open('<SRTファイルパス>', 'r', encoding='utf-8-sig') as f:
    content = f.read()

blocks = content.strip().split('\n\n')
entries = []
for block in blocks:
    lines = block.strip().split('\n')
    if len(lines) >= 3:
        entries.append((int(lines[0]), lines[1], '\n'.join(lines[2:])))

def parse_time(t):
    h, m, rest = t.split(':')
    s, ms = rest.split(',')
    return int(h)*3600 + int(m)*60 + int(s) + int(ms)/1000

total = len(entries)
over25 = sum(1 for _,_,t in entries if len(t) > 25)
range21_25 = sum(1 for _,_,t in entries if 21 <= len(t) <= 25)
under6 = sum(1 for _,_,t in entries if len(t) < 6)
zero_dur = sum(1 for _,tl,_ in entries if parse_time(tl.split(' --> ')[1]) <= parse_time(tl.split(' --> ')[0]))
gaps500 = 0
overlaps = 0
for i in range(len(entries)-1):
    end_t = parse_time(entries[i][1].split(' --> ')[1])
    start_t = parse_time(entries[i+1][1].split(' --> ')[0])
    g = start_t - end_t
    if g > 0.5: gaps500 += 1
    if g < -0.001: overlaps += 1

raw = open('<SRTファイルパス>', 'rb').read()
bom = 'OK' if raw[:3] == b'\xef\xbb\xbf' else 'NG'
crlf = 'OK' if b'\r\n' in raw else 'NG'

print(f'総エントリ: {total}')
print(f'25字超: {over25}件')
print(f'21-25字: {range21_25}件')
print(f'6字未満: {under6}件')
print(f'0ms表示: {zero_dur}件')
print(f'500ms超ギャップ: {gaps500}件')
print(f'重複: {overlaps}件')
print(f'UTF-8 BOM: {bom}')
print(f'CRLF: {crlf}')
"
```

### Step 5: 完了報告

以下をユーザーに伝える:

1. 生成されたSRTファイルの絶対パス
2. 品質チェック結果の表（エントリ数、25字超、21-25字、6字未満、ギャップ、重複、BOM/CRLF）
3. 「Premiere Proにインポートできます」と案内
4. **fpsについての補足**: Premiere ProのプロジェクトパネルではSRTが「30fps」と表示されるが、SRTフォーマットはミリ秒ベースのため再生タイミングへの影響はなく、内部的にはXMLのfpsでフレームスナップ済み

---

## パイプラインサマリー

```
WAV ──→ Whisper (word_timestamps=True) ──→ segments.json (キャッシュ)
                                          ──→ words.json (LLM用)
                                                ↓
XML ──→ カット点抽出 ──→ cut_before フラグ注入 ─┘
                                                ↓
                                    LLM セマンティック分割
                                    (意味の区切り + テキスト修正)
                                                ↓
                                          grouped.json
                                                ↓
                              assemble_srt (timing調整 + frame snap)
                                                ↓
                                            最終 SRT
```

---

## トラブルシューティング

| エラー | 対処 |
|---|---|
| `faster-whisper が見つかりません` | `pip3 install faster-whisper --break-system-packages` |
| Whisperがタイムアウト | タイムアウトを600000msに設定しているか確認 |
| Whisperハリュシネーションループ | `condition_on_previous_text=False` が必須（2026-03-07確認） |
| SRTがPremiere Proで文字化け | UTF-8 BOM + CRLFになっているか品質チェックで確認 |
| XMLパースエラー | Premiere Proから「Final Cut Pro XML」で再書き出し。prprojは不可 |
| words.jsonが大きすぎる | 30分超の動画は分割書き出しを検討 |

---

## スクリプト設定サマリー

スクリプト (`whisper_to_srt.py`) の主要設定。

- **固有名詞修正**: CORRECTIONSテーブル（スクリプト内）+ メモリの辞書で二重チェック
- **フィラー削除**: まあ、こう、ちょっと、もう、確かに、はい、えっと。複合語は否定先読みで保護
- **「ね」は削除しない**: 「〜ですね」等は共感・確認の意図的表現
- **テキスト正規化**: `っていう`→`という`、4桁数字にカンマ、漢数字+量詞→算用数字
- **タイミング**: pre-roll -80ms / post-roll +150ms / gap≤1500msは前テロップ延長 / フレームスナップ
- **文字数**: LLMセマンティック分割（推奨10-20字、許容6-25字、禁止26字以上）
- **ハリュシネーション対策**: `condition_on_previous_text=False` + `no_speech_threshold=0.6` + `hallucination_silence_threshold=2.0`
- **カット点**: XMLのV1トラックから抽出、ハード境界として使用、±200msスナップ

---

## XML解析仕様メモ

### FCP XML構造

- プレーンテキストXML（gzip不要）
- 時間単位: フレーム番号（FPSで秒に変換）
- FPS算出: `<timebase>30</timebase>` + `<ntsc>TRUE</ntsc>` → 29.97fps
- カット点: `<clipitem>` の `<start>` / `<end>` 属性

---

## 学習ワークフロー（継続改善サイクル）

SRT生成→手動微調整→フィードバックのサイクルで品質を継続改善する。

### サイクル

1. **カット編集完了** → WAV + XMLをClaude Codeに渡して `/srt` 実行
2. **SRT生成** → Premiere Proにインポートして手動で微調整
3. **微調整完了** → 修正済みSRT + WAV + XMLを渡して学習
4. **学習** → 微調整箇所を分析してメモリに蓄積（固有名詞・スタイル・分割パターン）

### 学習時に渡すファイル

```
@修正済みSRT @WAV @XML
```

---

## チャンネル学習メモリ

分析済み動画の結果は `memory/telop_channel_patterns.md` に蓄積される。
固有名詞辞書・テロップスタイル等の詳細はメモリを参照。

**分析済み**: No.767〜No.770, No.773（5本）

---

## 推奨WAV書き出し設定

**重要**: WAVはPremiere Proタイムラインの**OP以降の音声**を書き出すこと。

| 項目 | 推奨値 | 備考 |
|---|---|---|
| 書き出し範囲 | OP終了〜本編終了 | WAVの0秒 = タイムラインのOP終了位置 |
| サンプルレート | 16,000 Hz | Whisper内部処理と同一 |
| チャンネル | モノラル | ステレオ不要 |
| サンプルサイズ | 16-bit | 24-bitは不要 |
