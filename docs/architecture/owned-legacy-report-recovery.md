# Recover owned legacy report originals

Use the installed operator bootstrap against the existing owned local application
database. Configure `NEXAWEAVE_APPSTORE_DSN` with its explicit loopback
connection. Supply the exact database name and owner role, the owning principal,
the workspace and project UUIDs, and the registered legacy report ID.

```sh
python -m nexaweave_execution.operator_bootstrap export-legacy-report \
  --database DATABASE --owner-role ROLE --principal PRINCIPAL \
  --workspace-id WORKSPACE_UUID --project-id PROJECT_UUID \
  --legacy-report-id REPORT_ID --output ABSOLUTE_NEW_ZIP
```

Choose an unused absolute ZIP path under an existing private directory. The
operator refuses an occupied destination or a report outside the specified
owner and project. A successful export returns the report ID and the SHA-256
digests of the archive and both components. Save those digests separately from the archive.

The archive contains two stored entries in order, `meta.json` and
`full_report.md`. Each contains the exact registered bytes, including Unicode
and original line endings. The entries are ordinary data files with fixed
metadata. Treat the archive as private report content.

To recover into an owned project, verify the archive and component digests.
Extract only the two named files into a private directory and pass that
directory to the existing registration command. Use the report ID recorded in
the metadata and the target project's actual workspace and project UUIDs.

```sh
python -m nexaweave_execution.operator_bootstrap register-legacy-report \
  --database DATABASE --owner-role ROLE --principal PRINCIPAL \
  --workspace-id TARGET_WORKSPACE_UUID --project-id TARGET_PROJECT_UUID \
  --legacy-report-id REPORT_ID --input-dir ABSOLUTE_RECOVERED_DIRECTORY
```

Registration verifies the recovered pair and refuses a conflicting report
already registered under that ID. Verify the returned component digests
against the saved export receipt.
