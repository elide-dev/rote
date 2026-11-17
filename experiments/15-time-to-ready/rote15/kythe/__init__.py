"""Kythe comparison for experiment 15 (draft, UNSCORED; config/baseline-kythe-v1.toml, notes baselines/KYTHE.md).

Kythe (kythe.io) as an existing precomputed cross-reference index, for Java
consumers only (Kythe has no open-source Kotlin indexer). Two modes:

- cold: the consumer extracts (javac_extractor) and indexes (java_indexer) its
  own code and every closure release from its sources jar, against the
  consumer closure, then builds serving tables (write_tables) and queries them.
- precomputed: each closure release is extracted and indexed once, against its
  own producer classpath (00's producer records); the consumer indexes only its
  own code, concatenates the entries of its closure and builds serving tables.

Not integrated into baselines.py or the report.
"""
