(() => {
    const page = frappe.pages['document-chat'];
    const previous = page.get_adapter;

    class DinextDocumentChat extends page.Controller {
        call(method, args = {}) {
            return frappe.call({method: 'dinext_dms.chat.' + method, args}).then(r => r.message);
        }

        setupAdminActions() {
            // Scope is fixed when a user opens a conversation from the filtered catalog.
            this.wrapper.find('#chat-filters').hide();
        }

        bind() {
            super.bind();
            this.wrapper.find('#chat-messages').off('click', '.source-card');
        }

        async openSession(name) {
            if (frappe.get_route()[2] !== name) {
                await frappe.set_route('document-chat', 'dinext', name);
                return;
            }
            this.wrapper.find('#chat-messages, #active-filters, #chat-title').empty();
            this.messages.clear();
            this.session = null;
            await super.openSession(name);
        }

        renderContent(content) {
            return this.escape(content).replace(/\n/g, '<br>');
        }

        renderReferences(container, references) {
            super.renderReferences(container, references);
            container.find('.source-card').each((index, card) => {
                card.href = '/app/dinext-document-revision/' +
                    encodeURIComponent(references[index].revision);
            });
        }

        async createSession() {
            const result = await this.call('open_session');
            await frappe.set_route(...result.route);
        }

        async pollMessage(messageName) {
            if (messageName !== this.activeMessage) return;
            try {
                const message = await this.call('get_message', {message: messageName});
                if (messageName !== this.activeMessage) return;
                this.upsertMessage(message);
                if (!['Queued', 'Processing'].includes(message.status)) this.finishWatch();
            } catch (error) {
                if (messageName !== this.activeMessage) return;
                this.finishWatch();
                this.messages.clear();
                this.session = null;
                this.wrapper.find('#chat-messages, #active-filters, #chat-title, #session-list').empty();
            }
        }

        subscribeRealtime() {
            // The native poller fetches each result through the provider's current ACL.
        }
    }

    page.get_adapter = route => route[1] === 'dinext'
        ? {key: 'dinext/' + (route[2] || ''), session: route[2], controller: DinextDocumentChat}
        : previous?.(route);
})();
