"""Stock materialization and prepared-cache storage policy."""

POLICY = {"schemaVersion": 4, "maxPreparedBytes": 64 * 1024 * 1024,
          "largeInput": "normalized-source", "merger": "APKEditor",
          "signingMetadata": "preserve-original"}
