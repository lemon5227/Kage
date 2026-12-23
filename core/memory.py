"""What Kage remembers: one JSON line per memory in ~/.kage/data/raw_log.jsonl, searched by words.

Search is BM25 over Chinese character pairs, single characters (at a low weight) and latin words, in plain Python: no model,
no numpy. The previous version loaded a 1.5 GB English embedding model whose scores never reached a result (it
raised NameError on every search since eb642d6), so nothing is lost by leaving it out.
"""
from __future__ import annotations

from collections import Counter, defaultdict
import datetime
import heapq
import json
import logging
import math
import os
from pathlib import Path
import re
import threading
import uuid

logger = logging.getLogger(__name__)

MAX_ENTRIES = 10_000
K1, B = 1.2, 0.5
SINGLE = 0.25            # weight of one Chinese character; a pair counts 1
_RUN = re.compile(r'[\u4e00-\u9fff]+|[a-zA-Z0-9]+')
_FILLER = set('的了吗呢吧啊呀么是在有和与也都就还我你他她它您们这那个些着过到得地把被给让对从为什怎哪谁几多少用户')


def tokens(text: str) -> Counter:
    """Weighted terms. Filler characters are dropped from singles but stay inside pairs."""
    found: Counter = Counter()
    for run in _RUN.findall(str(text or '').lower()):
        if run[0] < '\u4e00':
            found[run] += 1
            continue
        for a, b in zip(run, run[1:]):
            if not (a in _FILLER and b in _FILLER):
                found[a + b] += 1
        for ch in run:
            if ch not in _FILLER:
                found[ch] += SINGLE
    return found


def _when(entry: dict) -> datetime.datetime | None:
    try:
        return datetime.datetime.fromisoformat(entry.get('timestamp', ''))
    except (ValueError, TypeError):
        return None


def _key(entry: dict) -> str:
    return entry.get('id') or f"{entry.get('timestamp', '')}|{entry.get('content', '')}"      # old lines have no id


def _shown(entry: dict) -> dict:
    return {'content': entry.get('content', ''), 'emotion': (entry.get('emotion_data') or {}).get('emotion', 'neutral'),
            'timestamp': entry.get('timestamp', ''), 'importance': entry.get('importance', 1),
            'type': entry.get('type', 'chat')}


class MemorySystem:
    def __init__(self, workspace_dir: str = '~/.kage', max_entries: int = MAX_ENTRIES):
        root = Path(workspace_dir).expanduser()
        (root / 'data').mkdir(parents=True, exist_ok=True)
        self.raw_log_file = str(root / 'data' / 'raw_log.jsonl')
        self._max = max_entries
        self._lock = threading.RLock()
        self._entries: list[dict] = []
        self._load()

    # --- storage ------------------------------------------------------------------------------------------------
    def _load(self) -> None:
        for _, entry in self._lines():
            if entry is not None:
                self._entries.append(entry)
        self._entries = self._entries[-self._max:]
        self._index()

    def _lines(self):
        """(raw line, entry or None) for the file; unreadable lines are kept, never rewritten away."""
        try:
            with open(self.raw_log_file, encoding='utf-8', errors='replace') as f:
                for line in f:
                    if not line.strip():
                        continue
                    try:
                        entry = json.loads(line)
                    except ValueError:
                        entry = None
                    if not isinstance(entry, dict):
                        logger.warning('memory: skipped an unreadable line')
                        entry = None
                    yield line if line.endswith('\n') else line + '\n', entry
        except FileNotFoundError:
            return

    def _rewrite(self, removed: set[str], changed: dict[str, dict] | None = None) -> None:
        """Apply removals and edits to the file (written beside it, then swapped in)."""
        changed = changed or {}
        draft = self.raw_log_file + '.new'
        with open(draft, 'w', encoding='utf-8') as f:
            for line, entry in self._lines():
                key = _key(entry) if entry else None
                if key in removed:
                    continue
                f.write(json.dumps(changed[key], ensure_ascii=False) + '\n' if key in changed else line)
            f.flush()
            os.fsync(f.fileno())
        os.replace(draft, self.raw_log_file)

    def _drop(self, positions: set[int], changed: dict[str, dict] | None = None) -> int:
        if positions or changed:
            self._rewrite({_key(self._entries[i]) for i in positions}, changed)
            self._entries = [e for i, e in enumerate(self._entries) if i not in positions]
            self._index()
        return len(positions)

    # --- index --------------------------------------------------------------------------------------------------
    def _index(self) -> None:
        self._postings: dict[str, dict[int, float]] = defaultdict(dict)
        self._lengths: list[float] = []
        for i, entry in enumerate(self._entries):
            self._add_to_index(i, entry)

    def _add_to_index(self, i: int, entry: dict) -> None:
        terms = tokens(entry.get('content', ''))
        for term, weight in terms.items():
            self._postings[term][i] = weight
        self._lengths.append(sum(terms.values()))

    def _scores(self, query: str) -> dict[int, float]:
        total = len(self._entries)
        average = (sum(self._lengths) / total if total else 0) or 1
        scores: dict[int, float] = defaultdict(float)
        for term, weight in tokens(query).items():
            hits = self._postings.get(term)
            if not hits:
                continue
            rarity = math.log(1 + (total - len(hits) + 0.5) / (len(hits) + 0.5)) * min(weight, 1)
            for i, count in hits.items():
                scores[i] += rarity * count * (K1 + 1) / (count + K1 * (1 - B + B * self._lengths[i] / average))
        return scores

    # --- adding -------------------------------------------------------------------------------------------------
    def add_memory(self, content: str, importance: int = 1, emotion: str = 'neutral', type: str = 'chat') -> None:
        entry = {'id': str(uuid.uuid4()), 'timestamp': datetime.datetime.now().isoformat(), 'content': content,
                 'emotion_data': {'emotion': emotion, 'emotion_conf': 1.0}, 'type': type, 'importance': importance}
        with self._lock:
            with open(self.raw_log_file, 'a', encoding='utf-8') as f:
                f.write(json.dumps(entry, ensure_ascii=False) + '\n')
            self._entries.append(entry)
            if len(self._entries) > self._max:
                self._make_room()
            else:
                self._add_to_index(len(self._entries) - 1, entry)

    def _make_room(self) -> None:
        """Leave the least important, oldest tenth out of search; the file keeps everything."""
        now = datetime.datetime.now()

        def staleness(i: int) -> float:
            when = _when(self._entries[i])
            age = (now - when).total_seconds() / 86400 if when else 999
            return age / max(self._entries[i].get('importance', 1), 1)
        out = set(heapq.nlargest(max(1, self._max // 10), range(len(self._entries) - 1), key=staleness))
        self._entries = [e for i, e in enumerate(self._entries) if i not in out]
        self._index()

    def add_fact(self, content: str, category: str = 'other', importance: int = 2, emotion: str = 'neutral') -> None:
        self.add_memory(content=content, importance=importance, emotion=emotion, type=f'fact:{category}')

    def knows(self, content: str) -> bool:
        with self._lock:
            return any(e.get('content') == content for e in self._entries)

    def add_conversation_facts(self, user_input: str, assistant_response: str = '', emotion: str = 'neutral') -> list[dict]:
        from core.memory_extractor import MemoryExtractor
        extractor = MemoryExtractor()
        stored = []
        for fact in extractor.extract_from_conversation(user_input=user_input, assistant_response=assistant_response,
                                                        emotion=emotion):
            self.add_fact(content=fact.content, category=fact.category, importance=fact.importance, emotion=emotion)
            stored.append(extractor.fact_to_dict(fact))
        return stored

    # --- finding ------------------------------------------------------------------------------------------------
    def bm25_search(self, query: str, n_results: int = 5) -> list[dict]:
        """Memories sharing words with the query, best first."""
        with self._lock:
            scores = self._scores(query)
            best = heapq.nlargest(max(n_results, 0), scores, key=lambda i: (scores[i], i))
            return [_shown(self._entries[i]) | {'score': scores[i]} for i in best]

    def recall(self, query: str, n_results: int = 5) -> list[dict]:
        """Matches first (importance nudges the order), then the most important known facts to fill up, because a
        fact can answer a question that shares no word with it ("忌口" / "不吃香菜"). Plain chat lines never fill."""
        with self._lock:
            scores = self._scores(query)
            top = max(scores.values(), default=0)
            rank = {i: s / top + 0.1 * min(self._entries[i].get('importance', 1), 5) / 5 for i, s in scores.items()
                    if s >= 0.2 * top}
            best = heapq.nlargest(max(n_results, 0), rank, key=lambda i: (rank[i], i))
            if len(best) < n_results:
                taken = set(best)
                facts = (i for i, e in enumerate(self._entries)
                         if i not in taken and e.get('type', 'chat') != 'chat' and e.get('importance', 1) >= 2)
                best += heapq.nlargest(n_results - len(best), facts,
                                       key=lambda i: (self._entries[i].get('importance', 1), i))
            return [_shown(self._entries[i]) for i in best]

    # --- upkeep -------------------------------------------------------------------------------------------------
    def _twins(self, threshold: float) -> list[list[int]]:
        """Groups of near-equal memories (Dice overlap of their terms), each led by its first entry."""
        terms = [set(tokens(e.get('content', ''))) for e in self._entries]
        groups, taken = [], set()
        for i, mine in enumerate(terms):
            if i in taken:
                continue
            shared = Counter(j for t in mine for j in self._postings.get(t, ()) if j > i and j not in taken)
            close = [j for j, n in shared.items() if 2 * n / (len(mine) + len(terms[j])) >= threshold]
            same = [j for j in range(i + 1, len(terms)) if not mine and j not in taken
                    and self._entries[j].get('content') == self._entries[i].get('content')]
            if close or same:
                groups.append([i, *sorted({*close, *same})])
                taken.update(groups[-1])
        return groups

    def deduplicate_memories(self, similarity_threshold: float = 0.85) -> int:
        """Only when the user asks for it. The newest of a group stays: it may be a correction."""
        with self._lock:
            return self._drop({j for group in self._twins(similarity_threshold) for j in group[:-1]})

    def merge_similar_facts(self, similarity_threshold: float = 0.75) -> int:
        """Keep the most important entry of each group, with the fullest wording and the highest importance."""
        with self._lock:
            out, changed = set(), {}
            for group in self._twins(similarity_threshold):
                members = [self._entries[i] for i in group]
                keep = max(group, key=lambda i: self._entries[i].get('importance', 1))
                entry = self._entries[keep]
                key = _key(entry)
                entry['content'] = max((m.get('content', '') for m in members), key=len)
                entry['importance'] = max(m.get('importance', 1) for m in members)
                entry['merged_from'] = len(group)
                changed[key] = entry
                out |= set(group) - {keep}
            return self._drop(out, changed)

    def forget_old_memories(self, max_age_days: int = 90, min_importance: int = 2, keep_recent_days: int = 7) -> int:
        """Forget what is older than max_age_days, or older than keep_recent_days and unimportant. Importance 4 and
        up stays."""
        now = datetime.datetime.now()
        with self._lock:
            out = set()
            for i, entry in enumerate(self._entries):
                when, importance = _when(entry), entry.get('importance', 1)
                if when is None or importance >= 4:
                    continue
                age = (now - when).total_seconds() / 86400
                if age > keep_recent_days and (age > max_age_days or importance < min_importance):
                    out.add(i)
            return self._drop(out)

    def get_entries(self, limit: int = 50, offset: int = 0, category: str = '') -> tuple[list[dict], int]:
        with self._lock:
            chosen = [e for e in self._entries if not category or e.get('type', '').startswith(f'fact:{category}')]
        return chosen[offset:offset + limit], len(chosen)

    def delete_entry(self, entry_id: str) -> bool:
        with self._lock:
            return bool(self._drop({i for i, e in enumerate(self._entries) if entry_id and e.get('id') == entry_id}))

    def clear_all(self) -> int:
        with self._lock:
            return self._drop(set(range(len(self._entries))))

    def get_stats(self) -> dict:
        return {'total_entries': len(self._entries)}
