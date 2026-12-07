"""Whisper token decoding: ids to text, and timestamp tokens to seconds.

ONLY THE DECODE DIRECTION EXISTS HERE, AND THAT IS THE WHOLE REASON THIS IS SMALL

Transcription never tokenises text — it emits ids and reads them back. Encoding is
what needs BPE merge ranks and a merge loop; decoding needs a vocabulary lookup and
the inverse of GPT-2's byte-level alphabet. So `tokenizers`/`transformers` (and torch
behind them) buy nothing here that a hundred lines does not.

THE BYTE-LEVEL ALPHABET IS NOT COSMETIC. Whisper's vocabulary stores UTF-8 BYTES
re-encoded as printable codepoints, so a token is not text and must not be treated as
text: naively joining token strings gives 'Ã©' where the audio said 'é', and 'Ġ' where
it said a space. Every non-ASCII transcript would be subtly corrupted while every
ASCII one looked perfect — which is exactly the kind of bug that ships. So the join
happens in BYTE space and the UTF-8 decode happens once, at the end, over the whole
segment.

TIMESTAMP TOKENS ARE PART OF THE VOCABULARY, not metadata alongside it. Whisper emits
``<|0.00|>`` … ``<|30.00|>`` in 0.02 s steps as ordinary tokens interleaved with text,
and the ids above ``<|0.00|>`` are all timestamps. That is what makes segmentation
possible without alignment — but it also means a decoder that does not recognise them
renders them into the transcript as literal '<|4.72|>' strings.

"""

from __future__ import annotations

import functools
import re
from typing import Any, Final

#: Whisper's timestamp resolution in seconds — the gap between consecutive timestamp
#: tokens. 30 s / 1500 encoder frames; also 2 × the 10 ms mel hop.
TIME_PRECISION: Final = 0.02

_TIMESTAMP_PREFIX: Final = "<|"
_TIMESTAMP_SUFFIX: Final = "|>"


class TokenizerError(ValueError):
    """The pinned ``tokenizer.json`` is not shaped the way decoding needs."""


#: ``<|en|>``, ``<|yue|>`` — a language tag and nothing else. See ``language_tokens``.
_LANGUAGE_TAG = re.compile(r"<\|([a-z]{2,3})\|>")


@functools.lru_cache(maxsize=1)
def _byte_decoder() -> dict[str, int]:
    """Inverse of GPT-2's ``bytes_to_unicode``: printable codepoint back to byte.

    The forward map exists so every byte has a printable, non-whitespace
    representation: the 188 bytes that are already printable map to themselves, and the
    remaining 68 are shifted into the private-use-ish range at 256+n. Reversing it is
    the only way back to real bytes.
    """
    printable = (
        list(range(ord("!"), ord("~") + 1))
        + list(range(ord("\xa1"), ord("\xac") + 1))
        + list(range(ord("\xae"), ord("\xff") + 1))
    )
    mapped = printable[:]
    shift = 0
    for byte in range(256):
        if byte not in printable:
            printable.append(byte)
            mapped.append(256 + shift)
            shift += 1
    return {chr(code): byte for byte, code in zip(printable, mapped, strict=True)}


@functools.lru_cache(maxsize=1)
def _byte_encoder() -> dict[int, str]:
    """GPT-2's ``bytes_to_unicode``: byte to printable codepoint.

    The forward direction of :func:`_byte_decoder`, needed to ENCODE a prompt. Derived
    from the same construction rather than inverted from the decoder's dict so a change to
    one cannot leave the pair disagreeing.
    """
    return {byte: char for char, byte in _byte_decoder().items()}


#: Whisper's own pre-tokenizer pattern (GPT-2's, as used by the Whisper tokenizer).
#: Splitting the prompt this way matters: BPE merges never cross a pre-token boundary, so
#: applying merges to a whole sentence produces different — and wrong — ids.
_PRETOKEN = re.compile(
    r"'s|'t|'re|'ve|'m|'ll|'d| ?[^\W\d_]+| ?\d+| ?[^\s\w\d]+|\s+(?!\S)|\s+",
)


class WhisperTokens:
    """Id-to-text decoding plus the special-token ids the decode loop needs.

    Built from the pinned ``tokenizer.json`` and ``generation_config.json`` — never
    from hardcoded ids. Whisper's special-token ids differ between the multilingual and
    English-only vocabularies (and moved again for large-v3's 128-mel release), so
    hardcoding ``50257`` and friends would produce a runner that works for one
    checkpoint and emits confident nonsense for another.
    """

    def __init__(self, tokenizer_json: dict[str, Any], generation_config: dict[str, Any]) -> None:
        model = tokenizer_json.get("model") or {}
        vocab = model.get("vocab")
        if not isinstance(vocab, dict) or not vocab:
            raise TokenizerError(
                "tokenizer.json has no model.vocab — cannot decode ids without a "
                "vocabulary, and refusing to fall back to a hardcoded one."
            )

        self._id_to_token: dict[int, str] = {int(v): k for k, v in vocab.items()}
        # Added tokens carry the specials (`<|startoftranscript|>`, the language tags,
        # the timestamps). They are a SEPARATE list from model.vocab and overlaying
        # them is required — without it every special id decodes as unknown.
        for entry in tokenizer_json.get("added_tokens") or []:
            if isinstance(entry, dict) and "id" in entry and "content" in entry:
                self._id_to_token[int(entry["id"])] = str(entry["content"])

        self._token_to_id: dict[str, int] = {
            token: index for index, token in self._id_to_token.items()
        }
        self._byte_decode = _byte_decoder()
        # Merges, as {(left, right): rank}. Optional: only `encode` needs them, and a
        # bundle without them can still decode perfectly well — so their absence is
        # reported when a prompt is actually requested, not at load.
        self._merge_rank: dict[tuple[str, str], int] = {}
        for rank, entry in enumerate(model.get("merges") or []):
            pair: tuple[str, ...] | None = None
            if isinstance(entry, str):
                parts = entry.split(" ")
                if len(parts) == 2:
                    pair = (parts[0], parts[1])
            elif isinstance(entry, (list, tuple)) and len(entry) == 2:
                # Newer `tokenizers` releases write merges as PAIRS rather than as one
                # space-joined string. Both shapes are accepted because the bundle is
                # pinned by digest and its exporter version is not this module's business.
                pair = (str(entry[0]), str(entry[1]))
            if pair is not None:
                self._merge_rank.setdefault(pair, rank)

        self.eos_id: int = self._resolve_id(generation_config, "eos_token_id", "<|endoftext|>")
        self.sot_id: int = self._resolve_id(
            generation_config, "decoder_start_token_id", "<|startoftranscript|>"
        )
        self.no_timestamps_id: int | None = self._token_to_id.get("<|notimestamps|>")
        self.transcribe_id: int | None = self._token_to_id.get("<|transcribe|>")
        self.translate_id: int | None = self._token_to_id.get("<|translate|>")
        #: ``<|startofprev|>`` — opens the PRIOR-TEXT section a prompt lives in. Absent
        #: from some English-only exports, so it is optional and a prompt is refused
        #: rather than misplaced when it is missing.
        self.sot_prev_id: int | None = self._token_to_id.get("<|startofprev|>")
        self.no_speech_id: int | None = self._token_to_id.get(
            "<|nospeech|>"
        ) or self._token_to_id.get("<|nocaptions|>")

        timestamp_begin = self._token_to_id.get("<|0.00|>")
        if timestamp_begin is None:
            raise TokenizerError(
                "tokenizer.json has no <|0.00|> token, so timestamp ids cannot be "
                "located. Timestamped output is B5's acceptance criterion, not an "
                "option, so this is fatal rather than a downgrade to plain text."
            )
        #: Every id at or above this is a timestamp token.
        self.timestamp_begin: int = timestamp_begin

        #: Lazily built by ``language_tokens``; scanning the whole vocabulary once is cheap
        #: but not free, and only the detection path needs it.
        self._language_tokens: dict[str, int] | None = None

    def _resolve_id(self, generation_config: dict[str, Any], key: str, fallback: str) -> int:
        """Prefer the generation config's id, fall back to the vocabulary's token."""
        value = generation_config.get(key)
        if isinstance(value, int):
            return value
        resolved = self._token_to_id.get(fallback)
        if resolved is None:
            raise TokenizerError(
                f"neither generation_config['{key}'] nor the token {fallback!r} is "
                "present; cannot determine the id the decode loop needs."
            )
        return resolved

    def language_id(self, language: str) -> int | None:
        """Id of a language tag like ``<|en|>``, or None if the vocabulary lacks it."""
        return self._token_to_id.get(f"<|{language}|>")

    @property
    def language_tokens(self) -> dict[str, int]:
        """Every language tag in the vocabulary, ``{"en": id, "fr": id, ...}``.

        Derived from the vocabulary by shape rather than from a hardcoded list of Whisper's
        99 languages: the list differs between model variants (``turbo`` adds Cantonese as
        ``yue``), and a stale copy would silently exclude a language the model can actually
        report — which shows up as a confident detection of the wrong one.

        ``<|xx|>`` and ``<|xxx|>`` of lowercase letters only. That excludes every other
        special by construction: the task and control tags are all longer
        (``<|transcribe|>``, ``<|notimestamps|>``, ``<|nospeech|>``), and timestamps carry
        digits and a dot (``<|0.00|>``).
        """
        if self._language_tokens is None:
            self._language_tokens = {
                match.group(1): token_id
                for token, token_id in self._token_to_id.items()
                if (match := _LANGUAGE_TAG.fullmatch(token)) is not None
            }
        return self._language_tokens

    def is_timestamp(self, token_id: int) -> bool:
        return token_id >= self.timestamp_begin

    def timestamp_seconds(self, token_id: int) -> float:
        """Seconds a timestamp token denotes, relative to the START OF THE CHUNK.

        Chunk-relative, never asset-relative: rebasing is the caller's job because only
        the caller knows the chunk's offset. Doing it here would make the offset
        invisible and double-applied rebases undetectable.
        """
        if not self.is_timestamp(token_id):
            raise TokenizerError(f"token {token_id} is not a timestamp token")
        return (token_id - self.timestamp_begin) * TIME_PRECISION

    def encode(self, text: str) -> list[int]:
        """Text to ids, byte-level BPE — the inverse of :meth:`decode`.

        Needed only for ``initial_prompt``: Whisper conditions on prior TEXT, so a
        caller-supplied prompt has to become ids the same way the model's own training data
        did. Anything less exact is worse than no prompt at all — a mis-tokenised prompt is
        still conditioning the decoder, just on tokens that never co-occur.

        Three parts, and each is load-bearing:

        * **Pre-tokenize with Whisper's own pattern.** BPE merges never cross a pre-token
          boundary, so applying merges across a whole sentence yields different ids.
        * **Map bytes to printable codepoints** before merging, because the merge table is
          written in that alphabet.
        * **Apply merges by RANK, lowest first**, repeatedly, until none applies. Greedily
          taking the leftmost applicable merge instead produces a valid-looking but
          different tokenisation.

        Raises:
            TokenizerError: When the bundle carries no ``model.merges``. Refused rather
                than skipped: silently dropping the prompt would leave the caller believing
                their domain vocabulary was applied.
        """
        if not self._merge_rank:
            raise TokenizerError(
                "tokenizer.json has no model.merges, so text cannot be encoded — an "
                "initial prompt cannot be honoured with this bundle. Refusing rather than "
                "ignoring it: a dropped prompt looks exactly like a prompt that did not "
                "help."
            )
        encoder = _byte_encoder()
        ids: list[int] = []
        for piece in _PRETOKEN.findall(text):
            if not piece:
                continue
            symbols = [encoder[byte] for byte in piece.encode("utf-8")]
            symbols = self._apply_merges(symbols)
            for symbol in symbols:
                token_id = self._token_to_id.get(symbol)
                if token_id is None:
                    # A symbol with no id means the merge table and the vocabulary
                    # disagree, which is a broken bundle rather than a bad prompt.
                    raise TokenizerError(
                        f"BPE produced the symbol {symbol!r}, which is not in model.vocab "
                        "— the merges and the vocabulary in this bundle disagree"
                    )
                ids.append(token_id)
        return ids

    def _apply_merges(self, symbols: list[str]) -> list[str]:
        """Merge adjacent pairs by lowest rank until no pair is mergeable."""
        while len(symbols) > 1:
            best_rank = None
            best_index = -1
            for index in range(len(symbols) - 1):
                rank = self._merge_rank.get((symbols[index], symbols[index + 1]))
                if rank is not None and (best_rank is None or rank < best_rank):
                    best_rank = rank
                    best_index = index
            if best_rank is None:
                break
            symbols[best_index : best_index + 2] = [symbols[best_index] + symbols[best_index + 1]]
        return symbols

    def decode(self, token_ids: list[int], *, skip_special: bool = True) -> str:
        """Ids to text, joining in BYTE space and decoding UTF-8 once at the end.

        Per-token UTF-8 decoding would corrupt every multi-byte character, because BPE
        splits mid-codepoint freely: 'é' is two bytes and can arrive as two tokens.
        Errors are replaced rather than raised — a truncated final codepoint at a chunk
        boundary should cost one glyph, not the transcript.
        """
        buffer = bytearray()
        for token_id in token_ids:
            if skip_special and (self.is_timestamp(token_id) or self._is_special(token_id)):
                continue
            token = self._id_to_token.get(token_id)
            if token is None:
                continue
            buffer.extend(self._byte_decode.get(char, ord("?")) for char in token)
        return buffer.decode("utf-8", errors="replace")

    def token_bytes(self, token_id: int) -> bytes:
        """One token's raw bytes, or empty for a special/timestamp token.

        Exposed because word-level probability needs to know where a WORD begins, and in
        this BPE alphabet that is a property of the token's first byte (0x20) rather than of
        the decoded string — by the time a run of tokens has been decoded together the
        boundaries are gone. Returning bytes rather than text is deliberate: a token can
        hold half a codepoint, so decoding one in isolation is exactly the corruption
        :meth:`decode` exists to avoid.
        """
        if self.is_timestamp(token_id) or self._is_special(token_id):
            return b""
        token = self._id_to_token.get(token_id)
        if token is None:
            return b""
        return bytes(self._byte_decode.get(char, ord("?")) for char in token)

    def _is_special(self, token_id: int) -> bool:
        token = self._id_to_token.get(token_id, "")
        return token.startswith(_TIMESTAMP_PREFIX) and token.endswith(_TIMESTAMP_SUFFIX)
