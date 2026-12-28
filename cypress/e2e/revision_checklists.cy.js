import { login, readyDeskDialog, visitDesk } from '../support/desk'

const sidebar = '.managed-sidebar:visible'
const sidebarBody = `${sidebar} > .sidebar-body`
const previewTab = `${sidebar} [data-fieldname="dms_preview"][role="tab"]`
const nameDialog = '.modal.show:visible:has(input[data-fieldname="title"])'
const edit = `${sidebar} button[data-action="edit"]`
const save = `${sidebar} button[data-action="save-edit"]`
const cancel = `${sidebar} button[data-action="cancel-edit"]`
const add = `${sidebar} button[data-action="add-checklist"]`
const tab = `${sidebar} [data-fieldname="dms_checklists"][role="tab"]`
const editor = `${sidebar} .dinext-checklist-editor:visible`
const panel = `${editor} .dinext-checklist-row-form`
const pencil = '.btn-open-row[role="button"]'
const api = '/api/method/dinext_dms.console.get_revision_fields'
const saveRevision = '**/api/method/dinext_dms.console.edit_document*'
const subject = 'textarea[data-fieldname="subject"]'
const project = 'input[data-fieldname="custom_dms_qa_checklist_project"]'
const count = 'input[data-fieldname="custom_dms_qa_checklist_count"]'
const completed = 'input[data-fieldname="completed"]'

function bodyScrollState({ body, defaultView }) {
  return {
    overflowY: defaultView.getComputedStyle(body).overflowY,
    scrollbarWidth: body.offsetWidth - body.clientWidth,
  }
}

describe("DMS revision checklists", () => {
  let fixture
  before(() => {
    fixture = Cypress.env('dmsChecklists')
    expect(fixture, 'isolated revision checklist fixture').to.have.keys('document', 'revision', 'project', 'doctype', 'actor')
  })

  const open = ({ width = 1440, height = 1000 } = {}) => {
    login(fixture.actor)
    // The Desk calendar notification is independent of the revision and may be disabled for the fixture user.
    cy.intercept('GET', '**/api/method/frappe.desk.doctype.event.event.get_events*', { message: [] })
    cy.viewport(width, height)
    const query = new URLSearchParams({ document: fixture.document, revision: fixture.revision, _lang: 'en' })
    visitDesk('/app/document-management-console?' + query)
    cy.get(sidebar).should('be.visible')
  }
  const checklist = () => cy.request({
    url: api, qs: { document: fixture.document, revision: fixture.revision },
  }).its('body.message.checklists')
  const history = () => cy.request({
    url: '/api/method/dinext_common.checklists.api.history',
    qs: { doctype: fixture.doctype, name: fixture.revision },
  }).its('body.message.events')
  const rows = () => cy.get(editor).find('details').first().find('.grid-body .grid-row')
  const editChecklist = () => {
    cy.get(edit).click()
    cy.get(tab).click()
  }

  it("shows the lists and progress in a dedicated revision tab", () => {
    open()
    cy.get(tab).click()
    cy.contains(editor + ' summary', 'Revision QA').should('be.visible')
    cy.get(editor).should('contain.text', '1/2')
    cy.get(editor).find('progress').should('have.attr', 'value', '1').and('have.attr', 'max', '2')
    cy.get(editor).find('.dinext-checklist-summary .indicator-pill').should('have.length', 1)
    cy.get(editor).find('.btn-open-row').should('not.exist')
    cy.get(editor).find('.grid-body [data-fieldname="completed"] input').should('have.length', 2)
    cy.get(editor).find('input[type="checkbox"]').each(input => expect(input).to.be.disabled)
  })

  it("preserves card and page scrolling when the checklist name dialog closes", () => {
    open({ height: 900 })
    cy.contains(sidebarBody + ' .text-preview-pre', 'Synthetic checklist acceptance').should('be.visible')

    const measure = ({ scrollHeight, clientHeight, scrollTop }) => ({
      overflow: scrollHeight - clientHeight,
      scrollTop,
    })
    let beforeCard, beforePage, beforeBody
    cy.get(sidebarBody).then(([element]) => { beforeCard = measure(element) })
    cy.document().then(document => {
      beforePage = measure(document.scrollingElement)
      beforeBody = bodyScrollState(document)
    })

    const checkBodyScroll = () => cy.document().should(document => {
      expect(bodyScrollState(document), 'outer page scrolling after the dialog closes').to.deep.eq(beforeBody)
    })

    function checkView() {
      cy.get(sidebarBody).should(([element]) => {
        const actual = measure(element)
        expect(actual.overflow, 'card vertical overflow').to.be.closeTo(beforeCard.overflow, 1)
        expect(actual.scrollTop, 'card scroll position').to.eq(beforeCard.scrollTop)
      })
      cy.document().should(document => {
        const actual = measure(document.scrollingElement)
        expect(actual.overflow, 'page vertical overflow').to.be.closeTo(beforePage.overflow, 1)
        expect(actual.scrollTop, 'page scroll position').to.eq(beforePage.scrollTop)
      })
      cy.get(previewTab).should('have.attr', 'aria-selected', 'true')
      cy.get(save).should('not.exist')
    }

    cy.get(add).click()
    readyDeskDialog(nameDialog).find('input[data-fieldname="title"]').should('be.focused')
    checkView()
    cy.get(nameDialog).find('.btn-modal-close').click()
    cy.get(nameDialog).should('not.exist')
    checkBodyScroll()
    checkView()

    cy.get(add).click()
    readyDeskDialog(nameDialog).find('input[data-fieldname="title"]').type('{esc}')
    cy.get(nameDialog).should('not.exist')
    checkBodyScroll()
    checkView()

    editChecklist()
    cy.get(add).click()
    readyDeskDialog(nameDialog).find('.btn-modal-close').click()
    cy.get(nameDialog).should('not.exist')
    checkBodyScroll()
    cy.get(tab).should('have.attr', 'aria-selected', 'true')
    cy.get(save).should('be.visible')
    cy.get(cancel).click()
  })

  it("adds a list from the lower toolbar immediately after Edit Tags", () => {
    open()
    cy.get(add).should('have.attr', 'aria-label', 'Add Checklist').prev().should('have.attr', 'data-action', 'edit-tags')
    let beforeBody
    cy.document().then(document => { beforeBody = bodyScrollState(document) })
    cy.get(add).click()
    cy.get('.modal:visible input[data-fieldname="title"]').type('Another revision checklist')
    cy.get('.modal:visible .modal-footer .btn-primary').click()
    cy.get('.modal:visible').should('not.exist')
    cy.document().should(document => {
      expect(bodyScrollState(document), 'outer page scrolling after adding a checklist').to.deep.eq(beforeBody)
    })
    cy.get(tab).should('have.attr', 'aria-selected', 'true')
    cy.contains(editor + ' summary', 'Another revision checklist').should('be.visible')
    checklist().its('summary.count').should('eq', 1)
    cy.intercept('POST', saveRevision).as('saveRevision')
    cy.get(save).click()
    cy.wait('@saveRevision').its('response.statusCode').should('eq', 200)
    checklist().its('summary.count').should('eq', 2)
    cy.get('@saveRevision.all').should('have.length', 1)
  })

  it("edits checklist cells inline and shows the progress and icons in both themes", () => {
    open()
    cy.get(edit).click()
    cy.get(tab).click()
    const row = () => cy.get(editor).find('details').first().find('.grid-body .grid-row').eq(1)
    row().find('.btn-open-row').should('be.visible')
    row().find('[data-fieldname="subject"] .static-area').click()
    row().find('textarea[data-fieldname="subject"]:visible').clear().type('Verify release').blur()
    row().find('input[data-fieldname="completed"]:visible').should('be.enabled').check()
    row().should('have.class', 'dinext-checklist-completed')
    cy.get(editor).find('progress').should('have.attr', 'value', '2')
    cy.intercept('POST', saveRevision).as('saveItems')
    cy.get(save).click()
    cy.wait('@saveItems').its('response.statusCode').should('eq', 200)
    checklist().its('items').should(items => expect(items.some(
      item => item.subject === 'Verify release' && item.completed === 1
    )).to.equal(true))
    cy.get(edit).should('be.visible')
    cy.get(tab).click()
    for (const theme of ['light', 'dark']) {
      cy.window().then(win => win.frappe.ui.set_theme(theme))
      cy.get('html').should('have.attr', 'data-theme', theme)
      cy.get(add).find('i').should('be.visible')
      cy.get(editor).find('progress').should('be.visible')
      cy.get(editor).find('.btn-open-row').should('not.exist')
      cy.get(editor).find('input[type="checkbox"]').each(input => expect(input).to.be.disabled)
      cy.get(editor).find('.dinext-checklist-completed [data-fieldname="subject"] .static-area:visible')
        .first().should('have.css', 'text-decoration-line', 'line-through')
      cy.get(sidebar).screenshot(`dms-checklists-${theme}`)
    }
  })

  it("opens a native row form in the card and keeps drafts across rows and tabs", () => {
    open({ width: 768 })
    editChecklist()
    for (const theme of ['light', 'dark']) {
      cy.window().then(win => win.frappe.ui.set_theme(theme))
      cy.get('html').should('have.attr', 'data-theme', theme)
      rows().first().find(pencil).click()
      cy.get('#freeze.grid-form').should('not.exist')
      cy.get(panel).find('button[aria-label="Close"]').scrollIntoView().find('.icon').should('be.visible')
      cy.get(save).should('be.visible')
      cy.get(sidebar).screenshot(`dms-checklist-row-${theme}`)
      cy.get(panel).should('be.visible').find(project).should('be.enabled').click()
      cy.get(panel).find('[data-fieldname="custom_dms_qa_checklist_policy"].frappe-control')
        .should('exist').find('input:visible').should('not.exist')
      cy.get(panel).find(subject).clear().type(`Unsaved ${theme}`)
      cy.get(panel).find(subject).trigger('keydown', { key: 'Escape' })
      cy.get(panel).should('not.exist')
      rows().first().find(pencil).should('be.focused').and('have.attr', 'aria-expanded', 'false')
    }
    rows().first().find(pencil).trigger('keydown', { key: 'Enter' })
    cy.get(panel).find(subject).should('have.value', 'Unsaved dark')
    rows().eq(1).find('.row-index').click()
    cy.get(panel).should('have.length', 1).find(subject).should('not.have.value', 'Unsaved dark')
    cy.contains(`${sidebar} [role="tab"]:visible`, 'Details').click()
    cy.get(panel).should('not.exist')
    cy.get(tab).click()
    rows().first().find(pencil).click()
    cy.get(panel).find(subject).should('have.value', 'Unsaved dark')
    cy.get(editor).contains('details > summary', 'Another revision checklist').click()
    cy.get(editor).find('details[open]').last().find('.grid-add-row').click()
    cy.get(editor).find('details[open]').last().find(pencil).click()
    cy.get(panel).should('have.length', 1).find(count).should('have.value', '7')
    cy.get(panel).find('button[aria-label="Close"]').click()
    cy.get(editor).find('details[open]').last().find(pencil).should('be.focused')
    cy.get(cancel).click()
    checklist().its('items.0.subject').should('eq', 'Collect files')
  })

  it("saves the newest input, waits for Link validation, and records completion once", () => {
    open()
    let previousEventCount
    history().then(events => { previousEventCount = events.length })
    editChecklist()
    rows().first().find(pencil).click()
    cy.get(panel).find(completed).uncheck()
    rows().first().should('not.have.class', 'dinext-checklist-completed')
    cy.get(editor).find('progress').should('have.attr', 'value', '1')
    cy.get(panel).find(count).clear().type('0')
    cy.get(panel).find(subject).clear().type('Reviewed in the revision')
    cy.intercept('POST', '**/api/method/frappe.client.validate_link', request => {
      request.continue(response => response.setDelay(700))
    }).as('validateChecklistLink')
    cy.intercept('POST', saveRevision).as('saveRow')
    cy.get(panel).find(project).type(fixture.project, { delay: 0 })
    // Activate Save without first committing the focused input via a blur.
    cy.get(save).trigger('click')
    cy.get(`${sidebar} .dms-card-layout`).should('have.attr', 'inert')
    cy.wait('@validateChecklistLink').its('response.body.message.name').should('eq', fixture.project)
    cy.wait('@saveRow').its('response.statusCode').should('eq', 200)
    cy.get(edit).should('be.visible')
    checklist().its('items.0').should('include', {
      subject: 'Reviewed in the revision', completed: 0,
      custom_dms_qa_checklist_project: fixture.project, custom_dms_qa_checklist_count: 0,
    })
    history().should(events => {
      expect(events).to.have.length(previousEventCount + 1)
      expect(events[0]).to.include({ completed: 0, actor: fixture.actor })
      expect(events[0].occurred_at).to.be.a('string').and.not.be.empty
    })
    editChecklist()
    rows().first().find(pencil).click()
    cy.get(panel).find(project).clear()
    cy.get(save).trigger('click')
    cy.wait('@saveRow').its('response.statusCode').should('eq', 200)
    checklist().its('items.0.custom_dms_qa_checklist_project').should(value => expect([null, '']).to.include(value))
    history().should(events => expect(events).to.have.length(previousEventCount + 1))
  })

  it("keeps an invalid or conflicting row draft and discards it on cancel", () => {
    open()
    let previousEventCount
    let savedSubject
    history().then(events => { previousEventCount = events.length })
    checklist().its('items.0.subject').then(value => { savedSubject = value })
    editChecklist()
    rows().first().find(pencil).click()
    cy.get(panel).find(subject).clear().type('Keep this draft')
    const missing = 'DMS-checklist-missing-project'
    cy.get(panel).find(project).type(missing, { delay: 0 })
    cy.get(save).click()
    const message = '.modal:visible:has(.msgprint)'
    readyDeskDialog(message).should('contain.text', `Could not find QA Project: ${missing}`)
      .find('.btn-modal-close').click()
    cy.get(message).should('not.exist')
    cy.get(panel).find(project).should('have.value', missing).clear()
    cy.get(panel).find(subject).should('have.value', 'Keep this draft')
    checklist().its('items.0.subject').should(value => expect(value).to.equal(savedSubject))

    cy.intercept('POST', saveRevision, { statusCode: 409, body: { exc_type: 'TimestampMismatchError' } }).as('conflict')
    cy.get(save).click()
    cy.wait('@conflict')
    cy.get(panel).find(subject).should('have.value', 'Keep this draft')
    cy.get(cancel).click()
    cy.get(edit).should('be.visible')
    checklist().its('items.0.subject').should(value => expect(value).to.equal(savedSubject))
    history().should(events => expect(events).to.have.length(previousEventCount))
  })

  it("discards the draft when Cancel is clicked during a pending field validation", () => {
    open()
    editChecklist()
    rows().first().find(pencil).click()
    cy.intercept('POST', '**/api/method/frappe.client.validate_link', request => {
      request.continue(response => response.setDelay(900))
    }).as('linkDuringCancel')
    cy.get(panel).find(project).type(fixture.project, { delay: 0 })
    cy.get(cancel).click()
    cy.get(edit).should('be.visible')
    cy.wait('@linkDuringCancel').its('response.statusCode').should('eq', 200)
    editChecklist()
    rows().first().find(pencil).click()
    cy.get(panel).find(project).should('have.value', '')
    cy.get(cancel).click()
  })

  it("uses the row form for new items when editable grid is disabled", () => {
    open()
    cy.get(tab).click()
    rows().should('have.length', 2)
    cy.window().then(win => {
      win.frappe.get_meta('Document Checklist Item').editable_grid = 0
    })
    editChecklist()
    cy.get(editor).find('details[open]').first().find('.grid-add-row').click()
    cy.get('#freeze.grid-form').should('not.exist')
    cy.get(panel).should('have.attr', 'aria-label', 'Edit Checklist Item').and('be.visible')
    cy.get(panel).find(subject).type('QA new row')
    cy.get(panel).find('button[aria-label="Delete"]').click()
    cy.get(panel).should('not.exist')
    rows().should('have.length', 2)
    cy.get(cancel).click()
    checklist().its('items').should('have.length', 2)
  })

  it("offers the completion history from the revision details", () => {
    open()
    cy.contains(`${sidebar} [role="tab"]:visible`, 'Details').click()
    cy.get(`${sidebar} button[aria-label="Checklist History"]:visible`).click()
    cy.get('.modal:visible .dinext-checklist-history').should('contain.text', 'Collect files')
  })
});
