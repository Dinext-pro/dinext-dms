[Русский](README.ru.md)

<!-- dinext-presentation:start -->
<p align="center">
  <a href="https://dinext.pro"><img src="docs/assets/readme/dinext-logo.png" alt="Dinext" width="128"></a>
</p>
<h1 align="center">Dinext DMS</h1>

<hr>

<p align="center">Manage document revisions, approvals and acknowledgment in Frappe Desk.</p>

<p align="center">
  <a href="https://dinext-screenshots.ikhmel.chatgpt.site/?group=document-management&amp;image=screen-c99a9b112f05"><img src="docs/assets/readme/overview-en.png" alt="Document catalog and PDF preview of the selected revision in the Document Management Console." width="960"></a>
</p>
<p align="center"><sub>Document catalog and PDF preview of the selected revision in the Document Management Console.</sub></p>

<p align="center">
  <a href="https://dinext.pro">Website</a> · <a href="https://docs.dinext.ru">Documentation</a>
</p>
<!-- dinext-presentation:end -->

# Dinext DMS

[Features](#-features) · [Installation](#-installation) · [Usage](#-usage) · [Configuration](#-configuration) · [Repository structure](#-repository-structure) · [Documentation](#-documentation)

## 📖 Overview

Dinext DMS extends Frappe Document Management for Dinext sites on Frappe and ERPNext v15. A single Document record keeps the file originals, metadata and history of its revisions. Readers continue to see the effective revision while an authorized editor prepares its successor.

Document owners, reviewers and readers work in the same console. Access follows Frappe permissions and the site's DMS rules, including the user's access to the selected revision and any linked business records.

Managed file versions use the standard **Document Version** in a protected Document table. DMS serves originals and PDFs from private storage after checking access to the selected revision. Managed chat keeps encrypted history in **Document Chat Session** and **Document Chat Message**.

## ✨ Features

- **Catalog.** Browse folders in Grid View, List Cards or Table View. Filter by category, tags and related records, save views, and use browser history to return to a folder or revision.
- **Document card.** Preview PDFs, switch revisions and edit metadata in place. Configure which fields require a new revision and which can change in the current revision.
- **Release and approval.** Select an approval Workflow by category, company or other conditions. Support role-based and explicitly assigned reviewers, comments and scheduled effective dates.
- **Acknowledgment.** Send tasks and scheduled email digests for a specific revision. Publishing a successor closes the previous revision's open tasks and keeps its decisions in history.
- **Search.** Find documents by text, number or revision ID. OCR provides searchable text. Optional semantic search, document chat and model-based tagging use the site's configured AI service.
- **Business records.** Link documents to projects, tasks or other Frappe records. Open them from **Attachments** or **View → Documents** where available.
- **File exchange.** Upload files, import from a monitored folder and import or export ZIP archives. Issue revocable guest links to a specific revision and manage deleted documents in Trash.

## ✅ Requirements

| Component | Installation baseline |
| --- | --- |
| Host | Linux with the system libraries required by Frappe and Document Management |
| Runtime | Python 3.12, Node.js 22, Yarn 1.22.22 and Bench 5.31.0 |
| Services | MariaDB 10.6 or later with `utf8mb4` and `utf8mb4_unicode_ci`, plus Redis |
| Document processing | Ghostscript, Tesseract and the OCR language packs you need, including Russian for Russian OCR. LibreOffice for conversion of supported Office formats. |
| Repository access | Read access to this repository and the GitHub sources in [apps.lock](apps.lock) |

The Ubuntu package list is in the [Dinext acceptance workflow](.github/workflows/dinext-acceptance.yml).

## 🚀 Installation

Start MariaDB and Redis. Set `DMS_REF` to the approved release tag or commit of Dinext DMS, then run the installer into a new bench directory.

```bash
git clone https://github.com/Dinext-pro/dinext-dms.git
cd dinext-dms
git switch --detach "${DMS_REF:?Set DMS_REF to the approved tag or commit}" &&
  bash scripts/install.sh "$HOME/dms-bench" dms.example.com
```

The installer uses the current DMS commit and the pinned dependencies in [apps.lock](apps.lock). It installs Frappe and ERPNext v15, Dinext Common and the Document Management fork, migrates the site and builds assets. Bench prompts for the database setup password and site Administrator password. Configure the web server, workers and scheduler before serving the new site.

The installer enables parallel approval and sets `server_script_enabled` on the new bench. When Frappe saves a `ToDo`, including an approval task, it runs the Dinext Common `IssueAssignUserGroup` server script.

The Document Management fork keeps the selected upstream commit on `dinext/vendor/main` and supports Frappe v15 on `dinext/main/v15`. Use the commit in the lock file to reproduce the installation. [Updating an existing site](#update-an-existing-site)

## 🛠️ Usage

1. In Desk, open **My Documents** at `/app/document-management-console`. The standard **Document** list at `/app/document` also opens managed documents in the console. Both open the effective revision by default.
2. Filter the catalog or enter an ID. For an explicit exact lookup, prefix a document or revision ID with `id:`. The sidebar opens the matching revision if your permissions and active filters allow it. To switch between text and meaning, use **Semantic Search** between the query field and **Chat with Documents**. The query stays in place when you switch modes. On a narrow screen, the control stays in the query row when the filters are collapsed.
3. Use **Edit** for metadata and **New Revision** to upload a replacement file. Select another accessible revision from the sidebar header. A direct revision link uses `/app/document/<document-id>?revision=<revision-id>`.
4. Send the draft for approval when its Workflow applies. If no route applies, a user with **Submit** permission can submit the revision directly. A positive decision releases the revision immediately or at its scheduled effective date. The supplied rework transition requires a comment and keeps the returned revision in history. Create a new draft to submit the corrections.
5. Use **Request Document Acknowledgment** on an eligible effective revision. With the supplied route, all assigned users with the **Dinext DMS Acknowledger** role and revision access acknowledge it. The default digest is scheduled for 09:00 in each recipient's time zone.

**My Tasks** filters open approvals and acknowledgments. If a document has tasks on several revisions, the task marker lets you choose the assigned revision. Revision links and original downloads identify the file version displayed in the card.

Open **Folders** next to the view controls to browse the folder tree. Use **New Folder** to create a child at the current location or enable **Is DMS** on an existing File folder. Set a document's location in **Folder**. The `folder` rule in **Document Field Versioning** controls whether moving it creates a new revision.

## 🔧 Configuration

### Site services

| Installer variable | Default |
| --- | --- |
| `DINEXT_DMS_PYTHON` | `python3.12` |
| `DINEXT_DMS_APPS_LOCK` | The checked-out `apps.lock` |
| `DINEXT_DMS_DB_HOST` | `127.0.0.1` |
| `DINEXT_DMS_DB_PORT` | `3306` |
| `DINEXT_DMS_DB_ROOT_USERNAME` | `root` |
| `DINEXT_DMS_REDIS_URL` | `redis://127.0.0.1:6379` |

### Access, Workflow and metadata

- **Access.** Assign the Frappe permissions, DMS roles and company access each user needs. In the **Permissions** section of **Document Category**, assign roles and departments to **View Only** or **Full Access**, then save the form. View allows reading, downloading and completing assigned approval or acknowledgment. Full access also permits changes within the user's native rights. New documents, attachment registration and ZIP imports list categories with full access.
- **Folder permissions.** In **My Documents**, open the folder menu and choose **Edit Folder**. Save the folder name, flags and permissions together. If someone changes the access settings while you are editing, reopen **Edit Folder** and reapply your changes. A folder inherits its nearest configured ancestor until you set its own rules. When either the category or the folder limits a revision to view, the document can be changed only after both allow full access. Moving a document to Trash or restoring it requires full access to every revision. When several assignments match, the most restrictive applies. Dinext uses these permissions for registered File records and Desk attachments too.
- **Example.** Suppose a role needs to edit contracts and only view policies. Assign it to **Full Access** in Contracts and **View Only** in Policies. Choose one access level per role or department within each category or folder.
- **Upgrade.** Existing category assignments become full access within native rights. New categories without assignments are closed. Existing folders inherit. Before upgrading, run `bench --site <site> execute dinext_dms.patches.apply_scope_access.preflight` to identify public originals that share a file address or require operator attention. Registration and migration move eligible originals to private storage. Use the folder menu to review or restore permissions after recovering the site and its private files.
- **Workflows.** Configure approval and acknowledgment on **Dinext Document Revision** in the standard **Workflow** form. Set `acknowledgment_state` as the state field for acknowledgment. Use the form to manage roles, steps, transitions, conditions and mandatory comments. Control direct **Submit** in **Role Permission Manager**. Editors request acknowledgment on an effective revision. Tasks and digests link to that revision and check each recipient's current access.
- **Document fields.** Use **Customize Form** to arrange fields and set permissions and dependencies. Set category overrides in **Document Category** and choose which edits create revisions in **Document Field Versioning**. The first revision captures Document defaults, including zero and unchecked values. Existing revisions and imports retain saved values. A hidden or read-only column remains protected while the user edits permitted columns. The sidebar and server apply the same field and category rules.

For conditional mandatory and read-only rules, use field references, comparisons and membership checks against literal lists. For `fn:name` rules, enable a Document Event Server Script with the same name and the **Before Save** event on the relevant DocType. The script can compare the proposed `doc` with `doc.get_doc_before_save()`.

### Related records, uploads and ZIP

Set global or DocType-specific **Document Link Rules** in **Document Management Settings**. Read access is sufficient by default, including for submitted targets. If there are multiple possible company links, set **Company Field Path** in the rule. The path can follow one intermediate Link. **View → Documents** appears on forms with a DMS link the user can read.

The Frappe upload limit applies to new files. **Export Retention (Hours)** controls the lifetime of generated ZIPs. Use `0` to disable scheduled export cleanup. Confirm ZIP import in the Desk session that prepared it. ZIP checks permissions when creating and downloading an archive. Regenerate temporary exports prepared by earlier versions.

### Folder ingestion and OCR

Enable **Folder Ingestion** in **Document Management Settings** and set the input path. In **Default Ingestion Owner**, choose an enabled DMS editor with access to the target category and a permitted default company. Choose a default category or map subfolders to categories.

The worker creates a draft under that user and moves the file to the done folder. If it cannot resolve the owner, category or company, it moves the file and an error note to the error folder. Retrying the same unchanged file from its original path reuses the revision when the destination settings and owner match.

Managed OCR uses the mode, language, text threshold and archived PDF options from **Document Management Settings**. Set **Matching Algorithm** on an active **Document Tag**. **None** is manual. **Any word** and **All words** look for one or all of the space-separated substrings in the pattern. **Exact match** finds the phrase within the text. **Regular expression** applies the stored pattern. These matches ignore case. For **Auto (Machine Learning)**, use meaningful tag names such as *Payment invoice*. The chat model classifies an OCR excerpt using those names.

Standalone Documents receive automatic tags after OCR. In Dinext, each revision has its own tags, including drafts and historical revisions. The card and catalog filters use the tags of the revision shown. **Edit Tags** changes the selected revision. A new revision starts with a copy of the source revision's manual tags. Upgrading copies existing shared tags into each existing revision as manual tags.

Automatic tagging runs in the background after OCR or a correction to the extracted text. Creating or changing a tag rule also rechecks saved revisions using their available text. A failed model request preserves the last confirmed automatic match and lets text rules run. Manual tags survive a recalculation. The configured chat API receives a bounded excerpt for AI tagging of drafts, effective revisions and historical revisions.

### Semantic search and document chat

Select **OpenAI Compatible** in **Document Management Settings**. Use **Chat Endpoint** and **RAG Chat Model** for chat and model-based tags. For vector search, enable **Enable Semantic Search (AI/FAISS)** and set **Embedding Endpoint** and **Embedding Model**. Store the key in **OpenAI Compatible API Key**. Chat uses text search when semantic search is off or returns no relevant indexed text.

Use **Dinext AI Connection Options** for a separate `query_embedding_model`, non-secret `chat_headers` or `embedding_headers`, and `chat_json_mode` set to `text` for services that accept JSON instructions in the prompt. Requests and documents use **Embedding Model** by default. Enable **Allow Internal AI Endpoints** for internal HTTPS addresses.

Use the standard context, chunking, retrieval, timeout and rate-limit settings to tune search and chat. **Check System Health** shows the configured connections and Dinext index. Newly published revisions are indexed automatically. If settings that affect embeddings have changed, use **Rebuild Dinext Document Index** under **Document Management Settings → Maintenance**. This operation sends text from effective revisions to the configured embedding service.

From the acceptance bench, run `bench --site localhost execute dinext_dms.tests.ai_smoke.run` to check the configured connections with synthetic text.

### DMS providers in Desk

Open **Global Search Settings → Fuzzy Search Settings** in Dinext Common.
Enable either provider or both. The switches only affect Desk.

- **DMS Full-Text Search** covers the effective revision's title, number, extracted
  file text and OCR subject to access. DMS uses the active language profiles
  from Common. Without them, standard full-text search remains available.
  Changing profiles queues a new Tantivy index on the long worker. DMS keeps
  the active index available until a successful switch and stops applying
  removed profiles immediately. Check the provider status and last build time.
  Retry a failed build with **Rebuild Index**. OCR languages are configured
  separately. Rebuilding text does not run OCR or regenerate embeddings.
- **DMS Semantic Search** requires the embedding connection and vector index
  configured in Document Management Settings. After Enter or Search the model
  receives the original query once. Suggestions, edits, paging, quoted phrases
  and identifiers do not trigger embedding requests. Desk displays text matches
  first, then adds unique results marked **By meaning**. Each link opens the
  authorized effective revision. An unavailable model leaves text results intact.

## 📦 Technologies

| Layer | Technology |
| --- | --- |
| Desk and console | Frappe and ERPNext v15, Frappe Document Management, Vue and JavaScript |
| Document and Workflow services | Python, Frappe DocTypes and Dinext Common |
| Data and background jobs | MariaDB, Redis and RQ workers |
| Processing and search | OCR and PDF conversion, text search and optional FAISS vector search |
| Verification | Frappe server tests, Cypress and GitHub Actions |

## 🗂️ Repository structure

```text
dinext-dms/
├── .cursor/           OpenSpec commands for the central store
├── .github/           GitHub Actions and acceptance utilities
├── .gitignore         Local and generated files excluded from Git
├── cypress/           Desk scenarios and reusable browser helpers
├── dinext_dms/        Application services, revision lifecycle and hooks
│   ├── defaults/      Settings and workflow defaults
│   ├── dinext_dms/    DocTypes, pages and workspaces
│   ├── public/        Desk adapter, styles and client assets
│   ├── tests/         Server tests and synthetic browser fixtures
│   └── translations/ Localized strings
├── docs/              README logo and screenshots
├── openspec/          Pointer to the shared specification store
├── scripts/           Installer and local acceptance entry points
├── apps.lock          Installed dependency sources and commit SHAs
├── cypress.config.js  Browser test configuration
├── pyproject.toml     Python package metadata
├── AGENTS.md          Dinext development instructions
└── README*.md        English and Russian repository guides
```

## 🔗 Flow chart

```mermaid
flowchart TD
    Desk["Document Management Console"] --> Access["Check document and revision access"]
    Access --> Draft["Upload or edit a working revision"]
    Draft --> Route{"Applicable approval Workflow?"}
    Route -->|Yes| Vote["Review in Dinext Workflow"]
    Route -->|No| Submit["Submit with Frappe permission"]
    Vote -->|Returned| History["Keep the returned revision in history"]
    History -->|New draft| Draft
    Vote -->|Approved| Release["Publish when the effective date arrives"]
    Submit --> Release
    Release --> Read["Preview, search and request acknowledgment"]
```

## 🤝 Contributing

Record the change in the shared OpenSpec store and follow the feature branch → `develop` → release branch → `main` process. Keep both READMEs in the same change. For local development and acceptance, use the main WSL site at `http://localhost:8000/` and separate synthetic projects.

## 📄 Documentation

- [Dinext documentation](https://docs.dinext.ru)
- [Dinext DMS acceptance runs](https://github.com/Dinext-pro/dinext-dms/actions/workflows/dinext-validation.yml)
- [Frappe Document Management upstream](https://github.com/ernestoruiz89/Frappe-Document-Management)
- [Installer](scripts/install.sh) · [Pinned dependencies](apps.lock) · [Acceptance workflow](.github/workflows/dinext-acceptance.yml)

### Upgrade an existing site

This version uses the new storage layout on clean installations. For a site with existing Dinext DMS records, use the instructions from its installed release. The commands below document maintenance of earlier installations.

Preview the derived File marks and the folder assignments of existing revisions before applying either change.

```bash
bench --site localhost execute dinext_dms.file_markers.reconcile
bench --site localhost execute dinext_dms.revisions.backfill_revision_folders
```

To apply the reported changes, repeat the first command with `--kwargs '{"dry_run": False}'` and the second with `--kwargs '{"apply": True}'`. Both operations can be repeated.

### Backup and restore

Pause document writes, the scheduler and workers while capturing the backup. From the bench directory, create a full Frappe backup with `bench --site "$site" backup --with-files --ignore-backup-conf`. Save the database, public and private file archives, configuration and encryption keys. Record the installed app SHAs with the backup.

If the site has stored DMS originals, include the entire `sites/$site/private/dinext_dms` directory in a separate archive. Frappe's private-file archive only includes `private/files`. Store the DMS archive alongside the database backup under the same access and encryption controls.

```bash
umask 077
tar -czf "$backup_dir/dinext-dms.tar.gz" -C "sites/$site/private" dinext_dms
```

On the target bench, check out the saved app versions. With the web service and workers stopped, restore the database and both Frappe file archives. Restore the protected site settings and encryption keys, keeping the target database connection settings. If the backup includes a DMS archive, extract it as the bench user before verifying the restored site.

```bash
bench --site "$target" restore "$database_backup" \
  --with-public-files "$public_files_backup" \
  --with-private-files "$private_files_backup"
if [[ -f "$backup_dir/dinext-dms.tar.gz" ]]; then
  tar -xzf "$backup_dir/dinext-dms.tar.gz" -C "sites/$target/private" --no-same-owner
fi
bench --site "$target" execute dinext_dms.integrity.verify_recovery
```

Before taking the backup, run `bench --site <site> execute dinext_dms.integrity.recovery_manifest --args '[["<document ID>"]]'` for the selected documents and store the output with the private backup. After restoring, repeat the command for the same IDs and compare both JSON files. They include votes, comments, the acting and represented users, links and file checksums.

Compare the sealed revision count to the source and confirm that `issues` is empty. Verify access, original SHA-256 values and the approval history before resuming writes and starting workers.

### Upgrade the revision lifecycle

On an existing site, keep the original Workflow definitions available to running processes. Pause the site's writers and take a database backup before applying the route cutover. The first command reports category coverage and route differences. Apply the change only after that check succeeds.

```bash
bench --site <site> execute dinext_dms.route_cutover.run
bench --site <site> execute dinext_dms.route_cutover.run --kwargs '{"apply": true}'
```

The command installs successor definitions for future approvals and preserves the definitions used by active tasks. Verify the revision identities and approved snapshots after updating the DMS metadata. On a fresh site, enable the supplied approval Workflow and set its activation conditions to require approval for a category, company or other revision fields. The Role Permission Manager controls direct Submit on `Dinext Document Revision`.

## 🧪 Tests

Run `bench --site <site> run-tests --app dinext_dms` with tests enabled on the acceptance site. From the DMS repository, run `bash .github/ci/verify-browser.sh <bench-directory> <results-directory>` to exercise the required Desk scenarios. It prepares synthetic documents, creates temporary Desk sessions and closes them on exit. The reporter records failed operations without their arguments. Other standalone Cypress specs can use the synthetic accounts from `dinext_dms.tests.fixtures.seed` and credentials supplied through the environment.

For `submitted_revision_workflow.cy.js`, run `dinext_dms.tests.fixtures.seed_revision_workflow_scenarios` with `bench --site <site> execute`. Pass its JSON result as `CYPRESS_dmsRevisionWorkflow` and the fixture password as `CYPRESS_dmsPassword`. The scenarios use freshly seeded revisions because votes and acknowledgment transitions change their state.

On a clean installation, CI verifies the pinned dependencies and checks restored originals, previews, reviewers, decisions and comments. The restore check resumes a pending approval. Browser coverage includes both Document providers. Concurrency tests use separate database connections and an RQ worker for scheduled release.

## License

Dinext DMS is licensed under the [GNU General Public License, version 3](LICENSE).

## Checklists in document revisions

Enable **Dinext Document Revision** in **Checklist Settings** in [Dinext Common](https://github.com/Dinext-pro/dinext-common). Open a revision in Documents and choose **Edit**. Use the **Add Checklist** icon in the lower toolbar after **Edit Tags** when both actions are available.

The **Checklists** tab shows the overall status and progress and a section per list. Edit items directly in the table. The pencil opens additional fields within the row. Save the revision to apply changes to the checklists and document fields together. Completed items are struck through. In view mode the checkboxes are disabled and edit actions are hidden. Open **Checklist History** in **Details** to see saved changes to completion.

A new revision copies the list structure and resets completion. Its history starts with its own saved actions. Checklists in review, superseded or withdrawn revisions are available for viewing. Editing the effective revision requires its normal permissions and preserves the checklist snapshot recorded when the revision was sealed.
