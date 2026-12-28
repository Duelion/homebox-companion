/**
 * SettingsService - Centralized state management for the Settings page
 *
 * Manages all settings-related data fetching, state, and mutations.
 * Follows the same pattern as ScanWorkflow with Svelte 5 runes.
 */

import { settingsLogger as log } from '#lib/utils/logger';
import {
	getConfig,
	getLogs,
	downloadLogs,
	getMcpActivity,
	downloadMcpActivity,
	getLLMDebugLogs,
	downloadLLMDebugLogs,
	getVersion,
	fieldPreferences,
	customFields,
	setDemoMode,
	getEmptyPreferences,
	type ConfigResponse,
	type LogsResponse,
	type FieldPreferences,
	type EffectiveDefaults,
	type CustomFieldDefinition,
} from '#lib/api/settings';
import { tags as tagsApi } from '#lib/api';
import type { Tag } from '#lib/types';
import { getLogBuffer, clearLogBuffer, exportLogs, type LogEntry } from '#lib/utils/logger';
import { chatStore } from '#lib/stores/chat.svelte';

// =============================================================================
// ERROR HANDLING HELPER
// =============================================================================

/**
 * Safely extract a user-friendly error message from any error type.
 * Handles Error instances, ApiError, objects with message properties,
 * arrays, and primitives. Returns a fallback string for unhandled cases.
 */
function getErrorMessage(error: unknown, fallback: string): string {
	if (error instanceof Error) {
		return error.message;
	}
	if (typeof error === 'string') {
		return error;
	}
	// Handle plain objects with a message property
	if (error && typeof error === 'object' && 'message' in error) {
		const msg = (error as { message: unknown }).message;
		if (typeof msg === 'string') {
			return msg;
		}
	}
	return fallback;
}

/** Default number of log lines to fetch */
const DEFAULT_LOG_LINES = 300;

// =============================================================================
// FIELD METADATA
// =============================================================================

export interface FieldMeta {
	key: keyof FieldPreferences;
	label: string;
}

/** Field metadata for display in the preferences form */
export const FIELD_META: FieldMeta[] = [
	{ key: 'name', label: 'Name' },
	{ key: 'description', label: 'Description' },
	{ key: 'quantity', label: 'Quantity' },
	{ key: 'manufacturer', label: 'Manufacturer' },
	{ key: 'model_number', label: 'Model Number' },
	{ key: 'serial_number', label: 'Serial Number' },
	{ key: 'purchase_price', label: 'Purchase Price' },
	{ key: 'purchase_from', label: 'Purchase From' },
	{ key: 'notes', label: 'Notes' },
];

// =============================================================================
// SETTINGS SERVICE CLASS
// =============================================================================

export class RemoteLog {
	file = $state<LogsResponse | null>(null);
	open = $state(false);
	loading = $state(false);
	downloading = $state(false);
	error = $state<string | null>(null);
	downloadError = $state<string | null>(null);
	private request?: AbortController;

	constructor(
		private load: typeof getLogs,
		private save: typeof downloadLogs
	) {}

	async toggle() {
		if (this.open) return this.clear();
		this.open = true;
		await this.refresh();
	}

	async refresh() {
		this.request?.abort();
		const request = (this.request = new AbortController());
		this.loading = true;
		this.downloading = false;
		this.downloadError = null;
		this.error = null;
		try {
			const file = await this.load(DEFAULT_LOG_LINES, request.signal);
			if (!request.signal.aborted) this.file = file;
		} catch (error) {
			if (!request.signal.aborted) this.error = getErrorMessage(error, 'Failed to load logs');
		} finally {
			if (!request.signal.aborted) this.loading = false;
		}
	}

	async download() {
		if (!this.file?.filename || this.downloading || this.loading) return;
		const request = (this.request = new AbortController());
		this.downloading = true;
		this.downloadError = null;
		try {
			await this.save(this.file, request.signal);
		} catch (error) {
			if (request.signal.aborted) return;
			const status = error instanceof Error && 'status' in error ? error.status : null;
			if (status === 409) this.downloadError = 'The log rotated. Refresh before downloading.';
			else if (status === 404)
				this.downloadError = 'The file is no longer available. Refresh to select the latest log.';
			else this.downloadError = getErrorMessage(error, 'Failed to download logs');
		} finally {
			if (!request.signal.aborted) this.downloading = false;
		}
	}

	clear() {
		this.request?.abort();
		this.file = null;
		this.error = null;
		this.downloadError = null;
		this.open = this.loading = this.downloading = false;
	}
}

class SettingsService {
	// =========================================================================
	// CORE CONFIG STATE
	// =========================================================================

	config = $state<ConfigResponse | null>(null);
	availableTags = $state<Tag[]>([]);

	// =========================================================================
	// VERSION/UPDATE STATE
	// =========================================================================

	updateAvailable = $state(false);
	latestVersion = $state<string | null>(null);

	// =========================================================================
	// SERVER LOGS STATE
	// =========================================================================

	serverLogs = new RemoteLog(getLogs, downloadLogs);
	llmDebugLog = new RemoteLog(getLLMDebugLogs, downloadLLMDebugLogs);
	mcpActivity = new RemoteLog(getMcpActivity, downloadMcpActivity);

	// =========================================================================
	// FRONTEND LOGS STATE
	// =========================================================================

	frontendLogs = $state<LogEntry[]>([]);
	showFrontendLogs = $state(false);

	// =========================================================================
	// FIELD PREFERENCES STATE
	// =========================================================================

	fieldPrefs = $state<FieldPreferences>(getEmptyPreferences());
	effectiveDefaults = $state<EffectiveDefaults | null>(null);

	showGeneralSettings = $state(false);
	showDefaultFields = $state(false);
	promptPreview = $state<string | null>(null);
	showPromptPreview = $state(false);

	// =========================================================================
	// CUSTOM FIELDS STATE
	// =========================================================================

	customFieldDefs = $state<CustomFieldDefinition[]>([]);
	showCustomFields = $state(false);

	// =========================================================================
	// LOADING STATES
	// =========================================================================

	isLoading = $state({
		config: true,

		fieldPrefs: false,
		promptPreview: false,
		updateCheck: false,
	});

	// =========================================================================
	// SAVE STATE FOR FIELD PREFS
	// =========================================================================

	saveState = $state<'idle' | 'saving' | 'success' | 'error'>('idle');

	// =========================================================================
	// ERROR STATES
	// =========================================================================

	errors = $state({
		init: null as string | null,

		fieldPrefs: null as string | null,
		updateCheck: null as string | null,
	});

	// =========================================================================
	// UI STATES
	// =========================================================================

	showAboutDetails = $state(false);
	updateCheckDone = $state(false);

	// Track cleanup timeouts
	private generation = 0;
	prefsReady = $state(false);
	customReady = $state(false);
	private prefsDirty = false;
	private customDirty = false;
	private feedbackTimer?: number;
	private _timeoutIds: number[] = [];

	private _promptPreviewRequest = 0;

	// =========================================================================
	// INITIALIZATION
	// =========================================================================

	/**
	 * Initialize settings data.
	 * Fetches config, version info, and tags in parallel.
	 */
	async initialize(): Promise<void> {
		const generation = ++this.generation;
		this.isLoading.config = true;
		this.errors.init = null;
		this.config = null;

		try {
			const [configResult, versionResult, tagsResult] = await Promise.allSettled([
				getConfig(),
				getVersion(true), // Force check for updates
				tagsApi.list(), // Auth-required call to detect expired sessions early
			]);

			if (generation !== this.generation) return;
			if (configResult.status === 'rejected') throw configResult.reason;
			this.config = configResult.value;
			setDemoMode(this.config.is_demo_mode, this.config.demo_mode_explicit);
			if (tagsResult.status === 'rejected') throw tagsResult.reason;
			this.availableTags = tagsResult.value;

			if (versionResult.status === 'fulfilled') {
				const version = versionResult.value;
				this.updateAvailable = Boolean(version.update_available && version.latest_version);
				this.latestVersion = version.latest_version;
			} else {
				this.updateAvailable = false;
				this.latestVersion = null;
			}

			// Eagerly load field preferences and custom fields
			await this.loadFieldPrefs();
		} catch (error) {
			if (generation !== this.generation) return;
			// If it's a 401, the session expired modal will already be shown
			log.error('Failed to load settings data:', error);
			this.errors.init = getErrorMessage(error, 'Failed to load settings');
		} finally {
			if (generation === this.generation) this.isLoading.config = false;
		}
	}

	// =========================================================================
	// FRONTEND LOGS
	// =========================================================================

	toggleFrontendLogs(): void {
		this.frontendLogs = [...getLogBuffer()];
		this.showFrontendLogs = !this.showFrontendLogs;
	}

	refreshFrontendLogs(): void {
		this.frontendLogs = [...getLogBuffer()];
	}

	clearFrontendLogs(): void {
		clearLogBuffer();
		this.frontendLogs = [];
	}

	exportFrontendLogs(): void {
		const json = exportLogs();
		const blob = new Blob([json], { type: 'application/json' });
		const url = window.URL.createObjectURL(blob);
		const a = document.createElement('a');
		a.href = url;
		a.download = `frontend-logs-${new Date().toISOString().split('T')[0]}.json`;
		document.body.appendChild(a);
		a.click();
		window.URL.revokeObjectURL(url);
		document.body.removeChild(a);
	}

	// =========================================================================
	// CHAT TRANSCRIPT (user-visible conversation from localStorage)
	// =========================================================================

	/**
	 * Export chat transcript (user-visible conversation) as JSON.
	 * This is the human-readable conversation the user sees in the chat UI.
	 */
	exportChatTranscript(): void {
		if (chatStore.messageCount === 0) {
			log.warn('No chat messages to export');
			return;
		}

		const json = chatStore.exportTranscript();
		const blob = new Blob([json], { type: 'application/json' });
		const url = window.URL.createObjectURL(blob);
		const a = document.createElement('a');
		a.href = url;
		a.download = `chat-transcript-${new Date().toISOString().split('T')[0]}.json`;
		document.body.appendChild(a);
		a.click();
		window.URL.revokeObjectURL(url);
		document.body.removeChild(a);
		log.success(`Exported ${chatStore.messageCount} chat messages`);
	}

	/**
	 * Clear all chat data: frontend localStorage and backend session.
	 * Uses chatStore.clearHistory() to ensure consistent state across all stores.
	 * Note: LLM debug logs are preserved (managed by loguru with automatic retention).
	 */
	async clearAllChatData(): Promise<void> {
		try {
			await chatStore.clearHistory();
			this.llmDebugLog.clear();
			log.success('All chat data cleared');
		} catch (error) {
			log.error('Failed to clear chat data:', error);
		}
	}

	// =========================================================================
	// FIELD PREFERENCES
	// =========================================================================

	/**
	 * Load field preferences, effective defaults, and custom fields.
	 * Called during initialization.
	 */
	async loadFieldPrefs(): Promise<void> {
		if (this.isLoading.fieldPrefs || this.saveState === 'saving') return;
		const generation = this.generation;
		this.isLoading.fieldPrefs = true;
		this.errors.fieldPrefs = null;
		const [prefs, defaults, custom] = await Promise.allSettled([
			this.prefsReady ? null : fieldPreferences.get(),
			this.effectiveDefaults ?? fieldPreferences.getEffectiveDefaults(),
			this.customReady ? null : customFields.list(),
		]);
		if (generation !== this.generation) return;
		if (prefs.status === 'fulfilled' && prefs.value) {
			this.fieldPrefs = prefs.value;
			this.prefsReady = true;
		}
		if (defaults.status === 'fulfilled') this.effectiveDefaults = defaults.value;
		if (custom.status === 'fulfilled' && custom.value) {
			this.customFieldDefs = custom.value;
			this.customReady = true;
		}
		const failure = [prefs, defaults, custom].find((result) => result.status === 'rejected');
		if (failure)
			this.errors.fieldPrefs = getErrorMessage(failure.reason, 'Failed to load preferences');
		this.isLoading.fieldPrefs = false;
	}

	private changed(section: 'preferences' | 'custom') {
		if (section === 'preferences') this.prefsDirty = true;
		else this.customDirty = true;
		this.saveState = 'idle';
		this.invalidatePromptPreview();
	}

	async saveFieldPrefs(): Promise<void> {
		if (this.isLoading.fieldPrefs || this.saveState === 'saving') return;
		const generation = this.generation;
		const savePrefs = this.prefsReady && this.prefsDirty;
		const saveCustom = this.customReady && this.customDirty;
		if (!savePrefs && !saveCustom) return;
		if (
			saveCustom &&
			this.customFieldDefs.some((f) => !f.name.trim() || !f.ai_instruction.trim())
		) {
			this.errors.fieldPrefs =
				'Enter a name and instructions for every custom field or remove the unfinished field.';
			return;
		}
		window.clearTimeout(this.feedbackTimer);
		this.saveState = 'saving';
		this.errors.fieldPrefs = null;
		const [prefs, custom] = await Promise.allSettled([
			savePrefs ? fieldPreferences.update($state.snapshot(this.fieldPrefs)) : null,
			saveCustom ? customFields.update($state.snapshot(this.customFieldDefs)) : null,
		]);
		if (generation !== this.generation) return;
		if (prefs.status === 'fulfilled' && prefs.value) {
			this.fieldPrefs = prefs.value;
			this.prefsDirty = false;
		}
		if (custom.status === 'fulfilled' && custom.value) {
			this.customFieldDefs = custom.value;
			this.customDirty = false;
		}
		this.invalidatePromptPreview();
		const failure = [prefs, custom].find((result) => result.status === 'rejected');
		if (failure) {
			this.errors.fieldPrefs = getErrorMessage(failure.reason, 'Failed to save settings');
			this.saveState = 'error';
			return;
		}
		this.saveState = 'success';
		this.feedbackTimer = window.setTimeout(() => {
			this.saveState = 'idle';
		}, 2000);
	}

	/**
	 * Update a single field preference value.
	 * Also clears the prompt preview cache.
	 */
	updateFieldPref(key: keyof FieldPreferences, value: string): void {
		this.fieldPrefs[key] = value.trim() || null;
		this.changed('preferences');
	}

	/**
	 * Reset a single field preference to null (default).
	 * Local-only: user must Save to persist.
	 */
	resetSingleFieldPref(key: keyof FieldPreferences): void {
		this.fieldPrefs[key] = null;
		this.changed('preferences');
	}

	toggleGeneralSettings(): void {
		this.showGeneralSettings = !this.showGeneralSettings;
	}

	toggleDefaultFields(): void {
		this.showDefaultFields = !this.showDefaultFields;
	}

	// =========================================================================
	// CUSTOM FIELDS
	// =========================================================================

	toggleCustomFields(): void {
		this.showCustomFields = !this.showCustomFields;
	}

	addCustomField(): void {
		this.customFieldDefs = [...this.customFieldDefs, { name: '', ai_instruction: '' }];
		this.changed('custom');
	}

	updateCustomFieldProp(index: number, prop: keyof CustomFieldDefinition, value: string): void {
		this.customFieldDefs[index][prop] = value;
		this.changed('custom');
	}

	removeCustomField(index: number): void {
		this.customFieldDefs = this.customFieldDefs.filter((_, i) => i !== index);
		this.changed('custom');
	}

	// =========================================================================
	// PROMPT PREVIEW
	// =========================================================================

	private invalidatePromptPreview(): void {
		this._promptPreviewRequest++;
		this.promptPreview = null;
		this.showPromptPreview = false;
		this.isLoading.promptPreview = false;
	}

	async togglePromptPreview(): Promise<void> {
		if (this.isLoading.promptPreview) return;
		// If already showing, just toggle off
		if (this.showPromptPreview) {
			this.showPromptPreview = false;
			return;
		}

		// If we have cached preview, just show it
		if (this.promptPreview) {
			this.showPromptPreview = true;
			return;
		}

		// Otherwise fetch the preview
		const request = ++this._promptPreviewRequest;
		this.isLoading.promptPreview = true;

		try {
			// Unwrap the $state proxy to get a plain object for serialization
			const prefsForPreview = $state.snapshot(this.fieldPrefs);
			const customFieldsSnapshot = $state.snapshot(this.customFieldDefs);
			const result = await fieldPreferences.getPromptPreview(prefsForPreview, customFieldsSnapshot);
			if (request !== this._promptPreviewRequest) return;
			this.promptPreview = result.prompt;
			this.showPromptPreview = true;
		} catch (error) {
			if (request !== this._promptPreviewRequest) return;
			log.error('Failed to load prompt preview:', error);
			this.errors.fieldPrefs = getErrorMessage(error, 'Failed to load preview');
		} finally {
			if (request === this._promptPreviewRequest) this.isLoading.promptPreview = false;
		}
	}

	// =========================================================================
	// VERSION CHECK
	// =========================================================================

	async checkForUpdates(): Promise<void> {
		const generation = this.generation;
		this.isLoading.updateCheck = true;
		this.errors.updateCheck = null;
		this.updateCheckDone = false;

		try {
			const versionResult = await getVersion(true);
			if (generation !== this.generation) return;

			if (!versionResult.latest_version) {
				this.errors.updateCheck = 'Unable to check for updates. Please try again.';
			} else if (versionResult.update_available) {
				this.updateAvailable = true;
				this.latestVersion = versionResult.latest_version;
			} else {
				this.updateAvailable = false;
				this.latestVersion = null;
				this.updateCheckDone = true;

				this._scheduleTimeout(() => {
					this.updateCheckDone = false;
				}, 5000);
			}
		} catch (error) {
			if (generation !== this.generation) return;
			log.error('Failed to check for updates:', error);
			this.errors.updateCheck = getErrorMessage(error, 'Failed to check for updates');
		} finally {
			if (generation === this.generation) this.isLoading.updateCheck = false;
		}
	}

	// =========================================================================
	// CLEANUP
	// =========================================================================

	clearRemoteLogs(): void {
		this.serverLogs.clear();
		this.llmDebugLog.clear();
		this.mcpActivity.clear();
		this.frontendLogs = [];
		this.showFrontendLogs = false;
	}

	clearScopedLogs(): void {
		this.clearRemoteLogs();
		clearLogBuffer();
	}

	/**
	 * Schedule a timeout with cleanup tracking.
	 */
	private _scheduleTimeout(callback: () => void, delay: number): void {
		const id = window.setTimeout(() => {
			callback();
			// Remove from tracking after execution
			const idx = this._timeoutIds.indexOf(id);
			if (idx !== -1) {
				this._timeoutIds.splice(idx, 1);
			}
		}, delay);
		this._timeoutIds.push(id);
	}

	/**
	 * Clean up any pending timeouts.
	 * Should be called when component unmounts.
	 */
	cleanup(): void {
		this.generation++;
		this.prefsReady = this.customReady = false;
		this.prefsDirty = this.customDirty = false;
		this.effectiveDefaults = null;
		this.isLoading.fieldPrefs = false;
		this.saveState = 'idle';
		window.clearTimeout(this.feedbackTimer);
		this.clearRemoteLogs();
		this.invalidatePromptPreview();
		for (const id of this._timeoutIds) {
			window.clearTimeout(id);
		}
		this._timeoutIds = [];
	}

	/**
	 * Reset all state (useful when logging out or switching views).
	 */
	reset(): void {
		this.cleanup();

		// Reset all state
		this.config = null;
		this.availableTags = [];
		this.updateAvailable = false;
		this.latestVersion = null;
		this.fieldPrefs = getEmptyPreferences();
		this.effectiveDefaults = null;
		this.showGeneralSettings = false;
		this.showDefaultFields = false;
		this.promptPreview = null;
		this.showPromptPreview = false;
		this.customFieldDefs = [];
		this.showCustomFields = false;

		this.showAboutDetails = false;
		this.updateCheckDone = false;
		this.saveState = 'idle';

		this.isLoading = {
			config: true,

			fieldPrefs: false,
			promptPreview: false,
			updateCheck: false,
		};

		this.errors = {
			init: null,

			fieldPrefs: null,
			updateCheck: null,
		};
	}
}

// =============================================================================
// SINGLETON EXPORT
// =============================================================================

export const settingsService = new SettingsService();
