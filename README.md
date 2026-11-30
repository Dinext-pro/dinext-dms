[Русская версия](README.ru.md)

# Dinext DMS

Dinext DMS connects Frappe Document Management to Dinext approvals. It registers archive documents and sends immutable revisions through the existing approval queue. The effective revision stays available while a successor is under review.

## Installation

Use a Linux host with Python 3.12, Node.js 22, Yarn 1.22.22, Bench 5.31.0, MariaDB 10.6 or later, and Redis. Install the system libraries required by Frappe and Document Management. For Russian OCR install Ghostscript, Tesseract and the Russian language pack. See the [CI workflow](.github/workflows/dinext-acceptance.yml) for the Ubuntu package list.

Clone this repository from GitHub and check out the commit to install. Start MariaDB and Redis and configure MariaDB to use `utf8mb4` and `utf8mb4_unicode_ci`. Run the installer from the checkout with a new bench directory and a site name.

```bash
bash scripts/install.sh "$HOME/dms-bench" dms.example.com
```

The installer uses the Git commits in [apps.lock](apps.lock) and the checked-out Dinext DMS commit. It installs stock Frappe and ERPNext v15, Dinext Common and the Document Management fork, then installs Dinext DMS, migrates the site and builds assets. The setup expects Redis and MariaDB on `127.0.0.1:6379` and `127.0.0.1:3306`. Set `DINEXT_DMS_REDIS_URL`, `DINEXT_DMS_DB_HOST`, `DINEXT_DMS_DB_PORT` and `DINEXT_DMS_DB_ROOT_USERNAME` to change those settings. Bench prompts for the database setup password and the site Administrator password. Configure the web server, workers and scheduler for the new bench before serving the site.

The fork tracks the selected upstream main commit in `dinext/vendor/main`. The supported Frappe v15 branch is `dinext/main/v15`. Use the pinned commit in `apps.lock` for installation. [Upgrade procedure and acceptance reports](https://github.com/Dinext-pro/dinext-docs/blob/docs/openspec/changes/integrate-frappe-dms/verification.md)

The installer enables parallel approvals on the site and sets `server_script_enabled` for the new bench. Dinext Common installs `IssueAssignUserGroup`, a server script that Frappe runs whenever it saves a `ToDo`, including DMS approval assignments.

For local Dinext development and acceptance use the main WSL site at `http://localhost:8000/` with synthetic projects. GitHub Actions runs the installer on a fresh temporary MariaDB and Redis instance.

## Use in Desk

Open **My Documents** at `/app/document-management-console` or the standard **Document** list at `/app/document`. Select a managed document in either view to see its available revisions, preview and actions. Both views open the effective revision by default. Use **Quick Edit** for document changes and **New Revision** for a replacement file. A direct link to a particular revision uses `/app/document/<document-id>?revision=<revision-id>`.

Create a Document Category for each mode. Set **Dinext Document Mode** and add the authorized roles to **Roles With Access**. Assign users the application roles and Company access they need. Installation and migration provide the standard approval and acknowledgment Workflows for `Dinext Document Revision`. Check the roles, selection order and notification settings before use.

The final approval submits and publishes the revision. A return for rework requires a comment and keeps the returned revision in history. Submit a new revision after making corrections. Editors can then request acknowledgment manually on a submitted revision. Assigned users with the **Dinext DMS Acknowledger** role and revision access must all acknowledge it. The default digest runs at 09:00 in each recipient’s time zone.

In the console, **My Tasks** shows pending approvals and acknowledgments. If you have tasks on multiple revisions of a document, the task marker asks which revision to open. Links and original downloads remain tied to the specific revision.

Use **Document Management Settings** to set a general link rule or a rule for an individual DocType. The default requires read access and allows submitted targets.

## Folder ingestion

In **Document Management Settings**, enable **Folder Ingestion** and set the input folder. Select an enabled Dinext DMS editor in **Default Ingestion Owner**. Give that user access to the destination category and set a default company they can use. Choose a default category or map subfolders to categories. The category determines the document mode.

The worker creates a working revision under the selected owner and moves the file to the done folder. If the owner, category or company is unavailable, the worker moves the file and an error note to the error folder. With the same owner and destination settings, retrying an unchanged file from its original path reuses the revision.

## Semantic search and document chat

Open **Document Management Settings** and enable **Enable Semantic Search (AI/FAISS)** for search and chat. Select **OpenAI Compatible** for **Chat Provider** and **Embedding Provider**. Enter `https://ai.api.cloud.yandex.net/v1` in **Chat Endpoint** and **Embedding Endpoint**.

Set **RAG Chat Model** to the full AI Studio URI, for example `gpt://<folder-id>/yandexgpt-5.1`. Set **Embedding Model** to `emb://<folder-id>/text-search-doc/latest` in the same folder. Dinext derives the corresponding query model. The service account needs the `ai.languageModels.user` role in that folder. Save its AI Studio API key in **OpenAI Compatible API Key**. [Yandex AI Studio authentication](https://aistudio.yandex.ru/en/docs/ai-studio/api-ref/authentication)

Use the `yc.ai.foundationModels.execute` scope for the API key. With **OpenAI Compatible API Key** empty, Dinext checks `YANDEX_API_KEY`, then `YANDEX_IAM_TOKEN` in the web and worker environments.

Use the standard context, chunking, retrieval, timeout and rate limit fields to tune search and chat. Newly published revisions enter the index automatically. For existing revisions or after changing the embedding model, chunk size or overlap, run `bench --site "$site" execute dinext_dms.semantic.rebuild_index`. This sends text from effective DMS revisions to AI Studio.

## Automatic document tags

Set **Matching Algorithm** on an active **Document Tag**. **None** leaves the tag for manual assignment. **Any word** and **All words** look for one or all of the space-separated substrings. **Exact match** looks for the complete phrase within the text. **Regular expression** applies the stored pattern. Text matching ignores case.

For **Auto (Machine Learning)**, give the tag a name that describes a document topic or type, such as *Payment invoice*. The configured Yandex AI Studio chat model classifies a limited excerpt of OCR text by the names of active tags. Dinext uses the existing chat settings above.

Tags are added after OCR on the current document. For a Dinext revision, the job runs after both OCR and publication have completed. Existing tags are kept. Use **Reprocess OCR** on a published revision to apply new rules to that document.

## Backup and restore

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

Compare the sealed revision count to the source and confirm that `issues` is empty. Verify access, original SHA-256 values and the approval history before resuming writes and starting workers.

## Upgrade the revision lifecycle

On an existing site, keep the original Workflow definitions available to running processes. Pause the site's writers and take a database backup before applying the route cutover. The first command reports category coverage and route differences. Apply the change only after that check succeeds.

```bash
bench --site <site> execute dinext_dms.route_cutover.run
bench --site <site> execute dinext_dms.route_cutover.run --kwargs '{"apply": true}'
```

The command installs successor definitions for future approvals and preserves the definitions used by active tasks. Verify the revision identities and approved snapshots after updating the DMS metadata. On a fresh site, enable the supplied approval Workflow and set its activation conditions to require approval for a category, company or other revision fields. The Role Permission Manager controls direct Submit on `Dinext Document Revision`.

## Tests

Run `bench --site <site> run-tests --app dinext_dms` with tests enabled for the acceptance environment. The Cypress scenarios use synthetic accounts created by `dinext_dms.tests.fixtures.seed` and read their password from the environment.

For `submitted_revision_workflow.cy.js`, run `dinext_dms.tests.fixtures.seed_revision_workflow_scenarios` with `bench --site <site> execute`. Pass its JSON result as `CYPRESS_dmsRevisionWorkflow` and the fixture password as `CYPRESS_dmsPassword`. The scenarios use freshly seeded revisions because votes and acknowledgment transitions change their state.
