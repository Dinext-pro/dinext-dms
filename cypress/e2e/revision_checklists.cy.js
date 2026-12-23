import { login, visitDesk } from '../support/desk'

const sidebar = '.managed-sidebar:visible'
const edit = `${sidebar} button[data-action="edit"]`
const save = `${sidebar} button[data-action="save-edit"]`
const add = `${sidebar} button[data-action="add-checklist"]`
const tab = `${sidebar} [data-fieldname="dms_checklists"][role="tab"]`
const editor = `${sidebar} .dinext-checklist-editor:visible`
const api = '/api/method/dinext_dms.console.get_revision_fields'

describe("DMS revision checklists", () => {
  let fixture
  before(() => {
    fixture = Cypress.env('dmsChecklists')
    expect(fixture, 'isolated revision checklist fixture').to.have.keys('document', 'revision')
  })

  const open = (user = undefined) => {
    login(user)
    // The Desk calendar notification is independent of the revision and may be disabled for the fixture user.
    cy.intercept('GET', '**/api/method/frappe.desk.doctype.event.event.get_events*', { message: [] })
    cy.viewport(1440, 1000)
    const query = new URLSearchParams({ document: fixture.document, revision: fixture.revision, _lang: 'en' })
    visitDesk('/app/document-management-console?' + query)
    cy.get(sidebar).should('be.visible')
  }
  const checklist = () => cy.request({
    url: api, qs: { document: fixture.document, revision: fixture.revision },
  }).its('body.message.checklists')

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

  it("adds a list from the lower toolbar immediately after Edit Tags", () => {
    open()
    cy.get(add).should('have.attr', 'aria-label', 'Add Checklist').prev().should('have.attr', 'data-action', 'edit-tags')
    cy.get(add).click()
    cy.get('.modal:visible input[data-fieldname="title"]').type('Another revision checklist')
    cy.get('.modal:visible .modal-footer .btn-primary').click()
    cy.get('.modal:visible').should('not.exist')
    cy.get(tab).click()
    cy.contains(editor + ' summary', 'Another revision checklist').should('be.visible')
    cy.intercept('POST', '**/api/method/dinext_dms.console.edit_document*').as('saveRevision')
    cy.get(save).click()
    cy.wait('@saveRevision').its('response.statusCode').should('eq', 200)
    checklist().its('summary.count').should('eq', 2)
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
    cy.intercept('POST', '**/api/method/dinext_dms.console.edit_document*').as('saveItems')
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

  it("offers the completion history from the revision details", () => {
    open()
    cy.contains(`${sidebar} [role="tab"]:visible`, 'Details').click()
    cy.get(`${sidebar} button[aria-label="Checklist History"]:visible`).click()
    cy.get('.modal:visible .dinext-checklist-history').should('contain.text', 'Collect files')
  })
});
