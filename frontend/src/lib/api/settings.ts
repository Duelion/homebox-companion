/**
 * Settings and configuration API endpoints
 */

import { settingsLogger } from '#lib/utils/logger';
import { requestBlobUrl, request } from './client';

// =============================================================================
// DEMO MODE STORAGE
// =============================================================================

const DEMO_PREFS_KEY = 'hbc_demo_field_preferences';
let isDemoMode = false;
let isDemoModeExplicit = false;

/** Set demo mode status (called after fetching config) */
export function setDemoMode(demoMode: boolean, explicitDemoMode: boolean = false): void {
	isDemoMode = demoMode;
	isDemoModeExplicit = explicitDemoMode;
}

/** Get demo mode status configured by HBC_DEMO_MODE. */
export function getIsDemoMode(): boolean {
	return isDemoMode;
}

/** Get explicit demo mode status (only HBC_DEMO_MODE env var, for security-sensitive features) */
export function getIsDemoModeExplicit(): boolean {
	return isDemoModeExplicit;
}

/** Get default empty preferences */
export function getEmptyPreferences(): FieldPreferences {
	return {
		output_language: null,
		default_tag_id: null,
		name: null,
		description: null,
		quantity: null,
		manufacturer: null,
		model_number: null,
		serial_number: null,
		purchase_price: null,
		purchase_from: null,
		notes: null,
		naming_examples: null,
	};
}

/** Load preferences from sessionStorage (demo mode) */
function loadDemoPreferences(): FieldPreferences {
	try {
		const stored = sessionStorage.getItem(DEMO_PREFS_KEY);
		if (stored) {
			return JSON.parse(stored) as FieldPreferences;
		}
	} catch {
		// Log parsing errors for debugging but don't break the app
		settingsLogger.warn('[Demo] Failed to load preferences from sessionStorage.');
	}
	return getEmptyPreferences();
}

/** Save preferences to sessionStorage (demo mode) */
function saveDemoPreferences(prefs: FieldPreferences): void {
	try {
		sessionStorage.setItem(DEMO_PREFS_KEY, JSON.stringify(prefs));
	} catch {
		// Log storage errors (e.g., quota exceeded) for debugging
		settingsLogger.warn('[Demo] Failed to save preferences to sessionStorage.');
	}
}

/** Clear preferences from sessionStorage (demo mode) - used by fieldPreferences.reset() */
function clearDemoPreferences(): void {
	try {
		sessionStorage.removeItem(DEMO_PREFS_KEY);
	} catch {
		// Log removal errors for debugging
		settingsLogger.warn('[Demo] Failed to clear preferences from sessionStorage.');
	}
}

/**
 * Filter out null/undefined values from preferences object.
 * Backend expects only non-null string values (uses defaults for missing fields).
 */
function filterNullValues(prefs: Partial<FieldPreferences>): Record<string, string> {
	const result: Record<string, string> = {};
	for (const [key, value] of Object.entries(prefs)) {
		if (value !== null && value !== undefined) {
			result[key] = value;
		}
	}
	return result;
}

// =============================================================================
// VERSION
// =============================================================================

export interface VersionResponse {
	version: string;
	latest_version: string | null;
	update_available: boolean;
}

export const getVersion = (forceCheck: boolean = false) =>
	request<VersionResponse>(`/version${forceCheck ? '?force_check=true' : ''}`);

// =============================================================================
// CONFIG
// =============================================================================

export interface ConfigResponse {
	auth_mode: 'legacy' | 'api_key';
	is_demo_mode: boolean;
	/** Explicit demo mode from HBC_DEMO_MODE env var only (not URL detection) */
	demo_mode_explicit: boolean;
	homebox_url: string;
	llm_model: string;
	ai_request_timeout_seconds: number;
	update_check_enabled: boolean;
	image_quality: string;
	log_level: string;
	log_llm_content?: boolean;
	capture_max_images: number;
	capture_max_file_size_mb: number;
	print_enabled: boolean;
}

export const getConfig = () => request<ConfigResponse>('/config');

// =============================================================================
// LOGS
// =============================================================================

export interface LogsResponse {
	logs: string;
	filename: string | null;
	total_lines: number | null;
	file_id?: string;
	truncated: boolean;
}

function logFiles(path: string) {
	return {
		preview: (lines: number, signal: AbortSignal) =>
			request<LogsResponse>(`${path}?view=tail&lines=${lines}`, { signal }),
		async download(file: LogsResponse, signal: AbortSignal) {
			if (!file.filename) return;
			const date = /_(\d{4}-\d{2}-\d{2})\.log$/.exec(file.filename)?.[1];
			const params = new URLSearchParams();
			if (date) params.set('date', date);
			if (file.file_id) params.set('file_id', file.file_id);
			await downloadLogFile(`${path}/download?${params}`, file.filename, signal);
		},
	};
}

export const { preview: getLogs, download: downloadLogs } = logFiles('/logs');
export const { preview: getLLMDebugLogs, download: downloadLLMDebugLogs } =
	logFiles('/logs/llm-debug');
export const { preview: getMcpActivity, download: downloadMcpActivity } = logFiles('/logs/mcp');

async function downloadLogFile(path: string, filename: string, signal?: AbortSignal) {
	const result = await requestBlobUrl(path, { signal });
	if (signal?.aborted) {
		result.revoke();
		signal.throwIfAborted();
	}

	// Create a temporary link and trigger download
	const a = document.createElement('a');
	a.href = result.url;
	a.download = filename;
	document.body.appendChild(a);
	a.click();

	// Cleanup
	result.revoke();
	document.body.removeChild(a);
}

// =============================================================================
// FIELD PREFERENCES
// =============================================================================

export interface FieldPreferences {
	output_language: string | null;
	default_tag_id: string | null;
	name: string | null;
	description: string | null;
	quantity: string | null;
	manufacturer: string | null;
	model_number: string | null;
	serial_number: string | null;
	purchase_price: string | null;
	purchase_from: string | null;
	notes: string | null;
	naming_examples: string | null;
}

/** Effective defaults (env var if set, otherwise hardcoded fallback) */
export interface EffectiveDefaults {
	output_language: string;
	default_tag_id: string | null;
	name: string;
	description: string;
	quantity: string;
	manufacturer: string;
	model_number: string;
	serial_number: string;
	purchase_price: string;
	purchase_from: string;
	notes: string;
	naming_examples: string;
}

export const fieldPreferences = {
	get: async (signal?: AbortSignal): Promise<FieldPreferences> => {
		signal?.throwIfAborted();
		// In demo mode, use sessionStorage instead of server
		if (isDemoMode) {
			return loadDemoPreferences();
		}
		return request<FieldPreferences>('/settings/field-preferences', { signal });
	},

	/** Get effective defaults (env var if set, otherwise hardcoded fallback) */
	getEffectiveDefaults: () => request<EffectiveDefaults>('/settings/effective-defaults'),

	update: async (prefs: Partial<FieldPreferences>): Promise<FieldPreferences> => {
		// In demo mode, save to sessionStorage instead of server
		if (isDemoMode) {
			// Merge with current prefs to handle partial updates
			const current = loadDemoPreferences();
			const updated: FieldPreferences = { ...current };

			// Only update fields that are explicitly provided (not undefined)
			for (const key of Object.keys(prefs) as (keyof FieldPreferences)[]) {
				if (key in prefs) {
					updated[key] = prefs[key] ?? null;
				}
			}

			saveDemoPreferences(updated);
			return updated;
		}

		return request<FieldPreferences>('/settings/field-preferences', {
			method: 'PUT',
			body: JSON.stringify(filterNullValues(prefs)),
		});
	},

	reset: async (): Promise<FieldPreferences> => {
		// In demo mode, clear sessionStorage instead of server
		if (isDemoMode) {
			clearDemoPreferences();
			return getEmptyPreferences();
		}
		return request<FieldPreferences>('/settings/field-preferences', {
			method: 'DELETE',
		});
	},

	getPromptPreview: (
		prefs: Partial<FieldPreferences>,
		customFieldDefs: CustomFieldDefinition[] = []
	) =>
		request<{ prompt: string }>('/settings/prompt-preview', {
			method: 'POST',
			body: JSON.stringify({
				field_preferences: filterNullValues(prefs),
				custom_fields: customFieldDefs,
			}),
		}),
};

// =============================================================================
// LLM PROFILES
// =============================================================================

export type ProfileStatus = 'primary' | 'fallback' | 'off';

export interface LLMProfile {
	name: string;
	model: string;
	has_api_key: boolean;
	invalid_options?: boolean;
	invalid_destination?: boolean;
	key_review_required?: boolean;
	fallback_unavailable?: boolean;
	disable_workers_ai_gemma_thinking?: boolean;
	key_cleared?: boolean;
	destination?: string;
	api_base: string | null;
	reasoning_effort?: string | null;
	advanced?: Record<string, unknown>;
	status: ProfileStatus;
}

export interface LLMProfileCreate {
	reuse_from?: string;
	name: string;
	model: string;
	api_key?: string | null;
	api_base?: string | null;
	reasoning_effort?: string | null;
	advanced_json?: string;
	status?: ProfileStatus;
}

export interface LLMProfileUpdate {
	disable_workers_ai_gemma_thinking?: boolean;
	inherit_key?: boolean;
	reuse_from?: string;
	new_name?: string | null;
	model?: string | null;
	api_key?: string | null;
	api_base?: string | null;
	reasoning_effort?: string | null;
	advanced_json?: string;
	status?: ProfileStatus | null;
}

export interface TestConnectionResponse {
	success: boolean;
	message: string;
	model_info?: {
		model: string;
		provider: string;
	} | null;
}

export interface ProfileCapabilities {
	effort_known?: boolean;
	sources?: Record<string, string>;
	levels: string[];
	parameters: string[];
	known: boolean;
	override?: boolean;
	error?: string;
	preview: Record<string, unknown>;
}
export const llmProfiles = {
	capabilities: (data: LLMProfileUpdate, signal: AbortSignal) =>
		request<ProfileCapabilities>('/llm/capabilities', {
			method: 'POST',
			body: JSON.stringify(data),
			signal,
		}),
	testDraft: (data: LLMProfileUpdate) =>
		request<TestConnectionResponse>('/llm/test-draft', {
			method: 'POST',
			body: JSON.stringify(data),
		}),
	/** List all LLM profiles (API keys masked) */
	list: () => request<{ profiles: LLMProfile[] }>('/llm/profiles'),

	/** Create a new LLM profile */
	create: (profile: LLMProfileCreate) =>
		request<LLMProfile>('/llm/profiles', {
			method: 'POST',
			body: JSON.stringify(profile),
		}),

	/** Update an existing LLM profile */
	update: (name: string, updates: LLMProfileUpdate) =>
		request<LLMProfile>(`/llm/profiles/${encodeURIComponent(name)}`, {
			method: 'PUT',
			body: JSON.stringify(updates),
		}),

	/** Delete an LLM profile */
	delete: (name: string) =>
		request<void>(`/llm/profiles/${encodeURIComponent(name)}`, {
			method: 'DELETE',
		}),

	/** Set a profile as the active one */
	activate: (name: string) =>
		request<LLMProfile>(`/llm/profiles/${encodeURIComponent(name)}/activate`, {
			method: 'POST',
		}),

	/** Test connection to an LLM profile */
	test: (name: string, overrides?: LLMProfileUpdate) =>
		request<TestConnectionResponse>(`/llm/profiles/${encodeURIComponent(name)}/test`, {
			method: 'POST',
			body: overrides ? JSON.stringify(overrides) : undefined,
		}),
};

// =============================================================================
// CUSTOM FIELD DEFINITIONS
// =============================================================================

export interface CustomFieldDefinition {
	name: string;
	ai_instruction: string;
}

export const customFields = {
	/** List all custom field definitions */
	list: () => request<CustomFieldDefinition[]>('/settings/custom-fields'),

	/** Replace all custom field definitions (idempotent) */
	update: (fields: CustomFieldDefinition[]) =>
		request<CustomFieldDefinition[]>('/settings/custom-fields', {
			method: 'PUT',
			body: JSON.stringify(fields),
		}),

	/** Delete a single custom field by name */
	deleteByName: (name: string) =>
		request<CustomFieldDefinition[]>(`/settings/custom-fields/${encodeURIComponent(name)}`, {
			method: 'DELETE',
		}),
};
