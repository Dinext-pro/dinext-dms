[Русская версия](README.ru.md)

# Dinext DMS

Dinext DMS connects Frappe Document Management to Dinext approvals. It registers archive documents and sends immutable revisions through the existing approval queue. The effective revision stays available while a successor is under review.

Install on a Dinext v15 site with the managed private File support in Dinext Platform and the corresponding Dinext integration branch of Document Management. The site also needs ERPNext, Dinext Common with parallel approvals and workflow scenarios, and DocType Permission. Install and migrate on a separate localhost site before accepting the change.

Create a Document Category for each mode. Set its **Dinext Document Mode** and **Dinext Category Access Role**, and assign application roles and Company access. For controlled documents, configure a standard Workflow for `Dinext Document Revision`; the supplied example can be installed by a System Manager with `bench --site <site> execute dinext_dms.workflow_setup.create_controlled_workflow`. Confirm its approver roles, selection order, and notification settings before use.

Open **Documents** in Desk at `/app/dinext-documents`. The project, task, contract and deal forms list related revisions in **Documents**. Managers use **My Approvals** to follow decisions. Original files are served through the revision permission check.

Purchase Invoice can include pinned DMS revisions in its approval fingerprint. To enable this, set `dinext_dms_invoice_evidence` in the site configuration before migration. Check open invoice approvals before adding the manifest field.

On a dedicated site with tests enabled, run `bench --site <site> run-tests --app dinext_dms`. The Cypress scenarios use synthetic users created by `dinext_dms.tests.fixtures.seed` and require a test account password from the environment.
