import { login, visitDesk } from '../support/desk'

const sidebar = '.managed-sidebar:visible'
const edit = `${sidebar} button[data-action="edit"]`
const save = `${sidebar} button[data-action="save-edit"]`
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
  })

  it("saves another named checklist through the existing revision editor", () => {
    open()
    cy.get(edit).click()
    cy.get(tab).click()
    cy.contains(editor + ' button', 'Add Checklist').click()
    cy.get('.modal:visible input[data-fieldname="title"]').type('Another revision checklist')
    cy.get('.modal:visible .modal-footer .btn-primary').click()
    cy.contains(editor + ' summary', 'Another revision checklist').should('be.visible')
    cy.intercept('POST', '**/api/method/dinext_dms.console.edit_document*').as('saveRevision')
    cy.get(save).click()
    cy.wait('@saveRevision').its('response.statusCode').should('eq', 200)
    checklist().its('summary.count').should('eq', 2)
  })

  it("offers the completion history from the revision details", () => {
    open()
    cy.contains(`${sidebar} [role="tab"]:visible`, 'Details').click()
    cy.contains(`${sidebar} button:visible`, 'Checklist History').click()
    cy.get('.modal:visible .dinext-checklist-history').should('contain.text', 'Collect files')
  })
});
