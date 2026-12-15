# Local scalable extraction

`profile_history.py` separates content I/O from model analysis. It uses Python's standard library, local SQLite, deterministic hashes and lexical selection. No model call, clustering service, upload or network access is required. `references/soul_schema.md` remains unchanged.

## Content scan and refresh

The initial run enumerates every eligible OMP JSONL file using depth-first `scandir` iterators. It does not accumulate a corpus-sized Python file list. JSONL is read incrementally. The maximum input line is 2 MiB; oversized lines are drained in chunks, skipped and counted. Tool/thinking/image blocks, expanded skill bodies and task-session prompts are excluded.

SQLite stores file metadata, byte offsets, line counters, minimal headers, branch state, and candidate summaries. Branch reply state is held in SQLite rather than an unbounded in-memory session tree. Reply excerpts are at most 320 characters, prompt excerpts at most 1,200; an explicit correction occurring later in a long prompt gets a nearby excerpt. All eligible user prompts are candidates, including first prompts and one-turn sessions; absent replies remain `null`.

`--batch-size` targets 250 work units. Cleanup chunks are also bounded to that size; combining a pending tail and a cleanup chunk can approach twice the target, plus constant file-status bookkeeping. Input entries, unchanged-file updates, cached grouping rows and cleanup deletions checkpoint in small batches. Each entry's evidence, branch state and byte offset commit together. A process interruption rolls back its uncommitted tail; rerunning continues committed per-file checkpoints. Large changed/removed-file cleanup is batched too, with inactive status persisted before stale evidence is removed. Derived groups can be rebuilt from the cache after interruption without opening unchanged transcripts.

A refresh still enumerates and stats files. It compares device, inode, size, nanosecond mtime and ctime plus parser options. An unchanged ready file is not opened, hashed or parsed. This is a metadata fast path, **not byte-identity proof**: metadata-preserving changes, unusual filesystem semantics and mutations after the observed snapshot require a fresh cache/refresh to detect. A new cache path forces a full scan. `--include-context-prompts` changes invalidate file parses. Cache-directory/source changes reconcile the inventory; a missing source is an empty inventory.

Changed files are invalidated and re-read from the beginning; append-only incremental parsing is deliberately not assumed. Vanished files are reconciled only after successful enumeration, then removed from active evidence. A verified per-file metadata mismatch, or `FileNotFoundError` from that transcript's stat/open checks, defers only that file: its status is committed as `deferred`, its byte/header/branch checkpoints and candidate evidence are cleared, and scanning continues with later files. The completed digest excludes it and reports `coverage.deferred_files`; stderr and stdout metrics report the distinct `deferred` count. Retry automatically on the next run from byte zero if the file is present; a file still absent from the next inventory is removed. Permission errors, general disk/read errors, directory-enumeration failures and SQLite failures still fail the run rather than being silently deferred. The digest becomes an empty `refresh_incomplete` marker at refresh start and is atomically replaced only on success. Never analyze an incomplete result.

SQLite uses WAL, FULL synchronous mode, an 8 MiB page-cache target and disk-backed temporary storage. One process should own each cache. Committed batches support process-interruption recovery; these settings are not an independent power-loss, filesystem, hardware or backup guarantee. SQLite cache disk use grows with observed candidates and metadata. Delete the local cache to discard indexed history.

## Repetition and diversity

1. A BLAKE2b-128 fingerprint of case-folded, whitespace-normalized full prompt text provides normalized exact deduplication. Identical wording can occur in multiple files; retain its observed occurrence count and first/last timestamps rather than send repeated text to the model. These counts may include copied fork history and are not independent confirmations. Hash collisions are theoretically possible.
2. Each unique prompt stores at most 64 deterministic bottom-k hashed word trigrams (character trigrams for short inputs), and eight deterministic affine MinHash-style signatures. Feature computation samples at most 8,192 characters across head/middle/tail of a large prompt; its small LRU also has a fixed entry cap.
3. Four bands of two signatures find existing cluster representatives through indexed SQLite buckets. At most 12 representatives per band are retrieved, at most **48 actual set-similarity comparisons per exact group**. Counters report the total and maximum comparisons observed. No all-pairs comparison is performed. A bounded-feature Jaccard score of at least 0.72 admits a near duplicate.
4. Clusters use one representative rather than transitive merging. MinHash-style collisions, bounded shingle samples, the 12-per-band cutoff, representative ordering and lexical similarity all introduce approximations: near duplicates can be missed and distinct intents can be grouped. These are lexical groups, not semantic topic labels. Deterministic ordering makes unchanged refreshes reproducible.
5. Keyword-detected explicit corrections/guardrails are kept separate from routine clusters. Up to one quarter of the record budget (maximum 16, at least one) is reserved for rare corrections. This heuristic recognizes English/Chinese markers; it can miss implicit corrections or label ordinary instructions as corrections.
6. Compact exact-prompt/project/month references retain temporal alternatives even when identical text repeats every month. The selector combines bounded pools for corrections, recency, projects, months and clusters, then greedily rewards uncovered projects/months/clusters. Deterministically hashed month alternatives prevent every month from offering the same prompt. One normalized exact prompt is selected at most once. Near duplicates may still be selected when needed for new project/time coverage or corrections.

The candidate pool is at most 17 times the record budget (one correction/rarity pool and four pools of four times the budget). It never contains every transcript in Python. The default model-facing digest is at most **64 records and 48,000 serialized Unicode characters including metadata/newline**; maximum configurable record count is 256. Metadata and excerpts count against the text limit. This is a character budget, not an exact tokenizer or a claim about model context tokens. Low budgets necessarily lose coverage; no algorithm here guarantees every topic or correction survives.

The digest separates per-exact-prompt and per-cluster frequency from selected evidence. Coverage reports the eligible cached population, while selected counts describe the actual bounded sample. `first_seen`/`last_seen` describe a normalized prompt's span; `sample_timestamp` identifies the chosen occurrence. Date bounds filter candidate occurrences before grouping. Missing timestamps are excluded when a date bound is supplied.

## Progress and privacy

Phases are `scan`, `scan-complete`, `group`, `select`, `complete`. A separate heartbeat thread emits processed/reused/changed/opened/deferred counts and monotonic elapsed time even while SQLite works. Default intervals: 5 seconds for a TTY, 30 seconds for non-TTY output. Short redirected runs produce only phase lines. `--progress-interval` overrides this; `--quiet` suppresses progress. Discovery has no known total, so no total or ETA is invented.

Progress is stderr only and contains neither session text nor paths. Stdout is one JSON metrics object, never JSONL evidence. The cache/digest contain private local excerpts, project paths and identifiers; defaults live under ignored `.ai-docs/distill-myself/`. Custom locations are the user's responsibility. New cache/digest files have owner-only permissions on POSIX. The skill tells OMP to analyze only the completed digest, not reopen raw history or read the cache into model context.

## Compatibility and validation

The raw `extract_interactions.py` exporter is unchanged: its preceding-reply contract still skips first prompts, and optional Codex/Claude adapters remain opt-in. The default OMP skill now calls `profile_history.py`; it does not widen history sources or the profile schema.

```bash
python3 -m unittest discover -s tests -v
OMP_BINARY=/absolute/path/to/omp python3 -m unittest discover -s tests -v
python3 scripts/benchmark_profile.py --sessions 100000
```

Tests cover mid-file committed resume; zero transcript reads and zero feature recomputation on unchanged refresh; updates/removals, mutation/disappearance deferral while later files complete, settling-file retry with unrelated cached input unopened, and fatal permission/disk/SQLite errors; first prompts and branch ancestry; hot-bucket saturation with an actual comparison cap; rare correction retention; temporal alternatives; record/text budgets; progress privacy, quiet output and permissions. Native OMP smoke checks separately cover discovery, skill URIs, the installed profile entry point, and `/skill:distill-myself` expansion against a keyless loopback stub. They do not test real-model analysis or SOUL quality.

## Synthetic benchmark

The benchmark creates exactly 100,000 header-plus-one-prompt OMP sessions in a new isolated workspace: 20 projects, 12 months, 20 named synthetic topics, four routine variants per topic, and 10 rare explicit corrections. This deliberately skewed workload tests redundant-history reduction; it is not a benchmark of 100,000 unique long sessions. The separate forced-signature-collision test stresses bucket saturation and its comparison bound.

Each run launches the public profile CLI in a fresh subprocess with a fresh synthetic HOME and no inherited credentials. Wall time is `perf_counter` around `subprocess.run`; peak memory is child `resource.getrusage(RUSAGE_SELF).ru_maxrss` (KiB on Linux, normalized on macOS). OS page caches are not flushed. Fixture generation time is separate; SQLite index and digest disk usage are not included in RSS. Results vary with hardware/filesystem. The benchmark prints first/refresh times, peak RSS, actual opens/reuse, comparison counts and selected project/month/cluster/correction/topic diversity.

Measured on the assigned Linux cloud computer using Python 3.12.16 with the default 250-unit batches, 64-record/48,000-character budgets:

| Run | Wall seconds | Peak RSS (KiB) | Transcripts opened | Files reused |
| --- | ---: | ---: | ---: | ---: |
| First full scan | 20.199 | 35,084 | 100,000 | 0 |
| Unchanged refresh | 3.003 | 34,424 | 0 | 100,000 |

This measurement was renewed after per-file race deferral was added; the stable benchmark inputs deferred zero files. Fixture generation took 6.034 seconds separately. Both runs selected 30 records / 22,224 serialized characters, covering 20 projects, all 12 months, all 20 named synthetic topics, 21 approximate clusters and all 10 rare corrections. The 100,000 observed entries formed 90 normalized exact groups. Each run made 701 actual candidate comparisons; maximum observed for any exact group was 18, below the configured hard cap of 48. These are redundancy-heavy synthetic measurements, not predictions for arbitrary long unique histories.

The separate saturated-bucket fixture forced colliding signatures for 321 exact groups (240 near-duplicate routine variants, 80 dissimilar topics and one rare correction): 3,308 actual comparisons, maximum 11 per group, and the rare correction remained in the eight-record digest.

The complete regression suite, including optional native OMP v19.6.1 smoke checks, passed 37 tests. Real-model profile generation, semantic quality, other operating systems and hardware power-loss behavior were not tested.
