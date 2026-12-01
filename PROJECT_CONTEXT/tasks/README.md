# Task Context Domain

`tasks/` owns task routing, structured outcome records, and the human-readable
ledger. Read `registry/index.yaml` for routing and expand only the referenced
domain file. The manifest selects whether fact records and their human-readable
ledger reside here or under the external private storage root; see
`records/README.md` for the current contract.

The old root YAML registry and old task directories are compatibility aliases;
new code and new documentation use this domain.
