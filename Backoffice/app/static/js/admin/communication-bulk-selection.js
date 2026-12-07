/**
 * Admin Communication Center - bulk user selection
 * Bulk selection modal filters, preview users, pagination and "add by filters" (winning definition of addUsersByFilters).
 * Classic script: must load after communication-grids.js and BEFORE communication.js, which
 * installs these methods on AdminNotifications.prototype (see applyAdminNotificationsMixins).
 * Methods moved verbatim from communication.js (FE-22); `this` is the AdminNotifications instance.
 */
(function () {
    'use strict';
    const methods = {
    // ========== Bulk Selection Enhanced Features ==========

    initBulkSelectionFeatures() {
        // Text search with debouncing
        const searchInput = document.getElementById('bulk-search-users');
        if (searchInput) {
            searchInput.addEventListener('input', () => {
                clearTimeout(this.previewTimeout);
                this.previewTimeout = setTimeout(() => {
                    this.previewPage = 1;
                    this.loadPreviewUsers();
                }, 500);
            });
        }

        // Role checkboxes
        document.querySelectorAll('.bulk-role-checkbox').forEach(checkbox => {
            checkbox.addEventListener('change', () => {
                this.updateRoleCount();
                this.previewPage = 1;
                this.loadPreviewUsers();
            });
        });

        // Toggle collapsible sections
        const toggleRoleFilters = document.getElementById('toggle-role-filters');
        const roleFiltersContent = document.getElementById('role-filters-content');
        const roleFiltersChevron = document.getElementById('role-filters-chevron');
        if (toggleRoleFilters && roleFiltersContent && roleFiltersChevron) {
            toggleRoleFilters.addEventListener('click', () => {
                const isHidden = roleFiltersContent.classList.contains('hidden');
                roleFiltersContent.classList.toggle('hidden');
                roleFiltersChevron.style.transform = isHidden ? 'rotate(180deg)' : 'rotate(0deg)';
            });
        }

        const toggleAssignmentFilters = document.getElementById('toggle-assignment-filters');
        const assignmentFiltersContent = document.getElementById('assignment-filters-content');
        const assignmentFiltersChevron = document.getElementById('assignment-filters-chevron');
        if (toggleAssignmentFilters && assignmentFiltersContent && assignmentFiltersChevron) {
            toggleAssignmentFilters.addEventListener('click', () => {
                const isHidden = assignmentFiltersContent.classList.contains('hidden');
                assignmentFiltersContent.classList.toggle('hidden');
                assignmentFiltersChevron.style.transform = isHidden ? 'rotate(180deg)' : 'rotate(0deg)';
            });
        }

        const toggleAccountStatus = document.getElementById('toggle-account-status');
        const accountStatusContent = document.getElementById('account-status-content');
        const accountStatusChevron = document.getElementById('account-status-chevron');
        if (toggleAccountStatus && accountStatusContent && accountStatusChevron) {
            toggleAccountStatus.addEventListener('click', () => {
                const isHidden = accountStatusContent.classList.contains('hidden');
                accountStatusContent.classList.toggle('hidden');
                accountStatusChevron.style.transform = isHidden ? 'rotate(180deg)' : 'rotate(0deg)';
            });
        }

        const toggleTemplateFilters = document.getElementById('toggle-template-filters');
        const templateFiltersContent = document.getElementById('template-filters-content');
        const templateFiltersChevron = document.getElementById('template-filters-chevron');
        if (toggleTemplateFilters && templateFiltersContent && templateFiltersChevron) {
            toggleTemplateFilters.addEventListener('click', () => {
                const isHidden = templateFiltersContent.classList.contains('hidden');
                templateFiltersContent.classList.toggle('hidden');
                templateFiltersChevron.style.transform = isHidden ? 'rotate(180deg)' : 'rotate(0deg)';
            });
        }

        const toggleAssignmentFormFilters = document.getElementById('toggle-assignment-form-filters');
        const assignmentFormFiltersContent = document.getElementById('assignment-form-filters-content');
        const assignmentFormFiltersChevron = document.getElementById('assignment-form-filters-chevron');
        if (toggleAssignmentFormFilters && assignmentFormFiltersContent && assignmentFormFiltersChevron) {
            toggleAssignmentFormFilters.addEventListener('click', () => {
                const isHidden = assignmentFormFiltersContent.classList.contains('hidden');
                assignmentFormFiltersContent.classList.toggle('hidden');
                assignmentFormFiltersChevron.style.transform = isHidden ? 'rotate(180deg)' : 'rotate(0deg)';
            });
        }

        // Account status checkboxes
        document.querySelectorAll('.bulk-account-status-checkbox').forEach(checkbox => {
            checkbox.addEventListener('change', () => {
                this.updateAccountStatusCount();
                this.previewPage = 1;
                this.loadPreviewUsers();
            });
        });

        // Assignment status checkboxes
        document.querySelectorAll('.bulk-assignment-status-checkbox').forEach(checkbox => {
            checkbox.addEventListener('change', () => {
                this.updateAssignmentStatusCount();
                this.checkAssignmentStatusForTemplateGroup();
                this.previewPage = 1;
                this.loadPreviewUsers();
            });
        });

        // Country multi-select (handled by Select2, but also listen for native change as fallback)
        const countrySelect = document.getElementById('bulk-select-country');
        if (countrySelect) {
            countrySelect.addEventListener('change', () => {
                this.updateCountryCount();
                this.previewPage = 1;
                this.loadPreviewUsers();
            });
        }

        // Entity type filter
        const entitySelect = document.getElementById('bulk-select-entity');
        if (entitySelect) {
            entitySelect.addEventListener('change', () => {
                this.previewPage = 1;
                this.loadPreviewUsers();
            });
        }


        // Template multi-select (handled by Select2, but also listen for native change as fallback)
        const templateSelect = document.getElementById('bulk-select-template');
        if (templateSelect) {
            templateSelect.addEventListener('change', () => {
                this.previewPage = 1;
                this.loadPreviewUsers();
            });
        }

        // Exclude already selected checkbox
        const excludeCheckbox = document.getElementById('bulk-exclude-selected');
        if (excludeCheckbox) {
            excludeCheckbox.addEventListener('change', () => {
                // Reload preview with new exclusion filter
                this.previewPage = 1;
                this.loadPreviewUsers();
            });
        }

        // Refresh preview button
        const refreshBtn = document.getElementById('refresh-preview');
        if (refreshBtn) {
            refreshBtn.addEventListener('click', () => {
                this.previewPage = 1;
                this.loadPreviewUsers();
            });
        }

        // Select all/none buttons
        const selectAllBtn = document.getElementById('bulk-select-all-preview');
        const deselectAllBtn = document.getElementById('bulk-deselect-all-preview');
        if (selectAllBtn) {
            selectAllBtn.addEventListener('click', () => {
                this.selectedPreviewUsers.clear();
                const excludeSelected = document.getElementById('bulk-exclude-selected')?.checked;
                this.previewUsers.forEach(user => {
                    if (!excludeSelected || !this.selectedUsers.has(user.id)) {
                        this.selectedPreviewUsers.add(user.id);
                    }
                });
                this.renderPreviewUsers();
            });
        }
        if (deselectAllBtn) {
            deselectAllBtn.addEventListener('click', () => {
                this.selectedPreviewUsers.clear();
                this.renderPreviewUsers();
            });
        }

        // Add selected users button
        const addSelectedBtn = document.getElementById('add-selected-users');
        if (addSelectedBtn) {
            addSelectedBtn.addEventListener('click', () => {
                this.addSelectedPreviewUsers();
            });
        }

        // Pagination
        const prevBtn = document.getElementById('preview-prev');
        const nextBtn = document.getElementById('preview-next');
        if (prevBtn) {
            prevBtn.addEventListener('click', () => {
                if (this.previewPage > 1) {
                    this.previewPage--;
                    this.loadPreviewUsers();
                }
            });
        }
        if (nextBtn) {
            nextBtn.addEventListener('click', () => {
                if (this.previewPage < this.previewTotalPages) {
                    this.previewPage++;
                    this.loadPreviewUsers();
                }
            });
        }

        // Load preview when modal opens
        const modal = document.getElementById('bulk-selection-modal');
        if (modal) {
            const observer = new MutationObserver((mutations) => {
                mutations.forEach((mutation) => {
                    if (!modal.classList.contains('hidden')) {
                        // Modal opened, load preview
                        this.previewPage = 1;
                        this.loadPreviewUsers();
                    }
                });
            });
            observer.observe(modal, { attributes: true, attributeFilter: ['class'] });
        }
    },

    updateRoleCount() {
        const checked = document.querySelectorAll('.bulk-role-checkbox:checked');
        const countEl = document.getElementById('bulk-role-count');
        if (countEl) {
            if (checked.length > 0) {
                countEl.textContent = `${checked.length} role(s) selected`;
            } else {
                countEl.textContent = '';
            }
        }
    },

    updateAccountStatusCount() {
        const checked = document.querySelectorAll('.bulk-account-status-checkbox:checked');
        const countEl = document.getElementById('bulk-account-status-count');
        if (countEl) {
            if (checked.length > 0) {
                countEl.textContent = `${checked.length} status${checked.length === 1 ? '' : 'es'} selected`;
            } else {
                countEl.textContent = '';
            }
        }
    },

    updateAssignmentStatusCount() {
        const checked = document.querySelectorAll('.bulk-assignment-status-checkbox:checked');
        const countEl = document.getElementById('bulk-assignment-status-count');
        if (countEl) {
            if (checked.length > 0) {
                countEl.textContent = `${checked.length} status${checked.length === 1 ? '' : 'es'} selected`;
            } else {
                countEl.textContent = '';
            }
        }
    },

    updateTemplateFilterCount() {
        window.CampaignAudienceCommon.updateMultiSelectCountDisplay(
            document.getElementById('bulk-select-template-filter'),
            document.getElementById('bulk-template-filter-count'),
            { none: 'No templates selected', singular: 'template', plural: 'templates' }
        );
    },

    updateAssignmentFormCount() {
        window.CampaignAudienceCommon.updateMultiSelectCountDisplay(
            document.getElementById('bulk-select-assignment-form'),
            document.getElementById('bulk-assignment-form-count'),
            { none: 'No assignments selected', singular: 'assignment', plural: 'assignments' }
        );
    },

    loadAssignmentsDropdown() {
        window.CampaignAudienceCommon.loadAssignmentsDropdown({
            allAssignments: this.allAssignments,
            onCountChange: () => this.updateAssignmentFormCount(),
            onFiltersChanged: () => {
                this.previewPage = 1;
                this.loadPreviewUsers();
            },
        });
    },

    filterAssignmentsByTemplates() {
        this.loadAssignmentsDropdown();
    },

    checkAssignmentStatusForTemplateGroup() {
        window.CampaignAudienceCommon.checkAssignmentStatusForTemplateGroup();
    },

    updateCountryCount() {
        window.CampaignAudienceCommon.updateCountryCount();
    },

    async loadPreviewUsers() {
        const loadingEl = document.getElementById('preview-loading');
        const previewList = document.getElementById('preview-users-list');

        if (loadingEl) loadingEl.classList.remove('hidden');
        if (previewList) previewList.replaceChildren();

        try {
            const params = this.buildFilterParams();
            params.append('page', this.previewPage);
            params.append('per_page', this.previewPerPage);

            const data = await _anFetch(`/notifications/api/admin/users/bulk?${params.toString()}`);
            if (data && data.success) {
                this.previewUsers = data.users || [];
                this.previewTotal = data.total || 0;
                this.previewTotalPages = data.total_pages || 1;
            } else {
                this.previewUsers = [];
                this.previewTotal = 0;
            }
            this.renderPreviewUsers();
            this.updatePreviewPagination();
        } catch (error) {
            console.error('Error loading preview users:', error);
            if (previewList) {
                previewList.replaceChildren();
                const p = document.createElement('p');
                p.className = 'text-sm text-red-600 text-center py-4';
                p.textContent = window.t('Error loading users. Please try again.');
                previewList.appendChild(p);
            }
        } finally {
            if (loadingEl) loadingEl.classList.add('hidden');
        }
    },

    buildFilterParams() {
        return window.CampaignAudienceCommon.buildBulkAudienceFilterParams(
            Array.from(this.selectedUsers.keys())
        );
    },

    renderPreviewUsers() {
        const previewList = document.getElementById('preview-users-list');
        const previewCount = document.getElementById('preview-count');
        const excludeSelected = document.getElementById('bulk-exclude-selected')?.checked;

        if (!previewList) return;

        // Update count
        if (previewCount) {
            previewCount.textContent = this.previewTotal;
        }

        if (this.previewUsers.length === 0) {
            previewList.replaceChildren();
            const p = document.createElement('p');
            p.className = 'text-sm text-gray-500 text-center py-8';
            p.textContent = window.t('No users match the current filters.');
            previewList.appendChild(p);
            document.getElementById('bulk-select-all-preview')?.classList.add('hidden');
            document.getElementById('bulk-deselect-all-preview')?.classList.add('hidden');
            document.getElementById('add-selected-users')?.classList.add('hidden');
            document.getElementById('bulk-selected-count')?.classList.add('hidden');
            return;
        }

        // Show select buttons
        document.getElementById('bulk-select-all-preview')?.classList.remove('hidden');
        document.getElementById('bulk-deselect-all-preview')?.classList.remove('hidden');
        const selectedCount = this.selectedPreviewUsers.size;
        if (selectedCount > 0) {
            document.getElementById('add-selected-users')?.classList.remove('hidden');
            document.getElementById('bulk-selected-count')?.classList.remove('hidden');
            const countNumber = document.getElementById('bulk-selected-number');
            if (countNumber) countNumber.textContent = selectedCount;
        } else {
            document.getElementById('add-selected-users')?.classList.add('hidden');
            document.getElementById('bulk-selected-count')?.classList.add('hidden');
        }

        // Render user table
        previewList.replaceChildren();
        const previewFrag = document.createRange().createContextualFragment(`
            <div class="overflow-x-auto">
                <table class="min-w-full divide-y divide-gray-200">
                    <thead class="bg-gray-50">
                        <tr>
                            <th scope="col" class="w-12 px-3 py-2 text-left">
                                <input type="checkbox"
                                       id="select-all-users-checkbox"
                                       class="h-4 w-4 text-blue-600 focus:ring-blue-500 border-gray-300 rounded">
                            </th>
                            <th scope="col" class="px-3 py-2 text-left text-xs font-medium text-gray-500 uppercase tracking-wider">Name</th>
                            <th scope="col" class="px-3 py-2 text-left text-xs font-medium text-gray-500 uppercase tracking-wider">Email</th>
                            <th scope="col" class="px-3 py-2 text-left text-xs font-medium text-gray-500 uppercase tracking-wider">Title</th>
                            <th scope="col" class="px-3 py-2 text-left text-xs font-medium text-gray-500 uppercase tracking-wider">Role</th>
                        </tr>
                    </thead>
                    <tbody class="bg-white divide-y divide-gray-200">
                        ${this.previewUsers.map(user => {
                            const isAlreadySelected = this.selectedUsers.has(user.id);
                            const isPreviewSelected = this.selectedPreviewUsers.has(user.id);
                            const canSelect = !excludeSelected || !isAlreadySelected;
                            const rowClass = isPreviewSelected ? 'bg-blue-50' : (isAlreadySelected ? 'bg-gray-50 opacity-75' : 'hover:bg-gray-50');

                            return `
                                <tr class="${rowClass} transition-colors">
                                    <td class="px-3 py-2 whitespace-nowrap">
                                        <input type="checkbox"
                                               class="preview-user-checkbox h-4 w-4 text-blue-600 focus:ring-blue-500 border-gray-300 rounded cursor-pointer ${!canSelect ? 'cursor-not-allowed opacity-50' : ''}"
                                               data-user-id="${user.id}"
                                               ${isPreviewSelected ? 'checked' : ''}
                                               ${!canSelect ? 'disabled' : ''}>
                                    </td>
                                    <td class="px-3 py-2 whitespace-nowrap">
                                        <div class="text-sm font-medium text-gray-900">
                                            ${this.escapeHtml(user.name || '—')}
                                            ${isAlreadySelected ? '<span class="ml-2 text-xs text-amber-600"><i class="fas fa-check-circle"></i></span>' : ''}
                                        </div>
                                    </td>
                                    <td class="px-3 py-2 whitespace-nowrap">
                                        <div class="text-sm text-gray-600">${this.escapeHtml(user.email)}</div>
                                    </td>
                                    <td class="px-3 py-2 whitespace-nowrap">
                                        <div class="text-sm text-gray-500">${user.title ? this.escapeHtml(user.title) : '—'}</div>
                                    </td>
                                    <td class="px-3 py-2 whitespace-nowrap">
                                        <span class="inline-flex px-2 py-0.5 text-xs font-medium rounded-full bg-blue-100 text-blue-800 capitalize">
                                            ${this.escapeHtml(this.formatRbacRoleCodes(user.rbac_role_codes || []))}
                                        </span>
                                    </td>
                                </tr>
                            `;
                        }).join('')}
                    </tbody>
                </table>
            </div>
        `);
        previewList.appendChild(previewFrag);

        // Add select all checkbox handler
        const selectAllCheckbox = document.getElementById('select-all-users-checkbox');
        if (selectAllCheckbox) {
            const allSelected = this.previewUsers.length > 0 &&
                               this.previewUsers.every(u => this.selectedPreviewUsers.has(u.id) || (excludeSelected && this.selectedUsers.has(u.id)));
            selectAllCheckbox.checked = allSelected;

            selectAllCheckbox.addEventListener('change', (e) => {
                if (e.target.checked) {
                    // Select all selectable users
                    this.previewUsers.forEach(user => {
                        if (!excludeSelected || !this.selectedUsers.has(user.id)) {
                            this.selectedPreviewUsers.add(user.id);
                        }
                    });
                } else {
                    // Deselect all
                    this.previewUsers.forEach(user => {
                        this.selectedPreviewUsers.delete(user.id);
                    });
                }
                this.renderPreviewUsers();
            });
        }

        // Attach checkbox handlers
        previewList.querySelectorAll('.preview-user-checkbox').forEach(checkbox => {
            checkbox.addEventListener('change', (e) => {
                const userId = parseInt(e.target.dataset.userId);
                if (e.target.checked) {
                    this.selectedPreviewUsers.add(userId);
                } else {
                    this.selectedPreviewUsers.delete(userId);
                }
                this.renderPreviewUsers();
            });
        });
    },

    updatePreviewPagination() {
        const paginationEl = document.getElementById('preview-pagination');
        const prevBtn = document.getElementById('preview-prev');
        const nextBtn = document.getElementById('preview-next');
        const pageInfo = document.getElementById('preview-page-info');
        const paginationInfo = document.getElementById('preview-pagination-info');

        if (this.previewTotalPages > 1) {
            if (paginationEl) paginationEl.classList.remove('hidden');
            if (prevBtn) prevBtn.disabled = this.previewPage <= 1;
            if (nextBtn) nextBtn.disabled = this.previewPage >= this.previewTotalPages;
            if (pageInfo) {
                pageInfo.textContent = `Page ${this.previewPage} of ${this.previewTotalPages}`;
            }
            if (paginationInfo) {
                const start = (this.previewPage - 1) * this.previewPerPage + 1;
                const end = Math.min(this.previewPage * this.previewPerPage, this.previewTotal);
                paginationInfo.textContent = `Showing ${start}-${end} of ${this.previewTotal} users`;
            }
        } else {
            if (paginationEl) paginationEl.classList.add('hidden');
            if (paginationInfo) {
                paginationInfo.textContent = this.previewTotal > 0 ? `Total: ${this.previewTotal} user(s)` : '';
            }
        }
    },

    async addSelectedPreviewUsers() {
        const selectedIds = Array.from(this.selectedPreviewUsers);
        if (selectedIds.length === 0) {
            return;
        }

        try {
            const params = this.buildFilterParams();
            params.append('page', this.previewPage);
            params.append('per_page', this.previewPerPage);

            const data = await _anFetch(`/notifications/api/admin/users/bulk?${params.toString()}`);
            if (data && data.success && data.users) {
                let added = 0;
                data.users.forEach(user => {
                    if (this.selectedPreviewUsers.has(user.id) && !this.selectedUsers.has(user.id)) {
                        this.selectedUsers.set(user.id, {
                            id: user.id,
                            name: user.name || user.email,
                            email: user.email,
                            rbac_role_codes: user.rbac_role_codes || []
                        });
                        added++;
                    }
                });
                this.updateSelectedUsersDisplay();
                this.selectedPreviewUsers.clear();
                this.loadPreviewUsers();
            }
        } catch (error) {
            console.error('Error adding selected users:', error);
        }
    },

    // Update addUsersByFilters to use new filter system
    async addUsersByFilters() {
        // Use preview loading logic but add all users
        const params = this.buildFilterParams();

        try {
            const data = await _anFetch(`/notifications/api/admin/users/bulk?${params.toString()}`);
            if (data && data.success && data.users) {
                    // For "Add All", we need to get all pages
                    let allUsers = [...(data.users || [])];
                    if (data.total_pages > 1) {
                        for (let page = 2; page <= data.total_pages; page++) {
                            const pageParams = this.buildFilterParams();
                            pageParams.append('page', page);
                            pageParams.append('per_page', this.previewPerPage);
                            try {
                                const pageData = await _anFetch(`/notifications/api/admin/users/bulk?${pageParams.toString()}`);
                                if (pageData?.success && pageData?.users) allUsers.push(...pageData.users);
                            } catch (_) { /* skip page */ }
                        }
                    }

                    let added = 0;
                    allUsers.forEach(user => {
                        if (!this.selectedUsers.has(user.id)) {
                            this.selectedUsers.set(user.id, {
                                id: user.id,
                                name: user.name || user.email,
                                email: user.email,
                                rbac_role_codes: user.rbac_role_codes || []
                            });
                            added++;
                        }
                    });

                    this.updateSelectedUsersDisplay();

                    if (added > 0) {
                        setTimeout(() => this.closeBulkSelectionModal(), 1500);
                    }
            }
        } catch (error) {
            console.error('Error loading users by filters:', error);
        }
    },
    };

    (window.__adminNotificationsMixins = window.__adminNotificationsMixins || []).push(methods);
})();
