"""Stock materialization and prepared-cache storage policy."""

POLICY = {"schemaVersion": 3, "maxPreparedBytes": 64 * 1024 * 1024,
          "largeInput": "normalized-source", "merger": "APKEditor"}
