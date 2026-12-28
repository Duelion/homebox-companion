/**
 * Chat Store - Svelte 5 Class-based State
 *
 * Manages conversation state for the chat assistant including
 * messages, streaming state, and pending approvals.
 */

import { browser } from '$app/env';
import { chat, type ChatEvent, type ChatStatusResponse, type PendingApproval } from '../api/chat';
import { locationNavigator } from '../services/locationNavigator.svelte';
import { chatLogger as log } from '../utils/logger';
import { tagStore } from './tags.svelte';
import { authStore } from './auth.svelte';
import { collectionStore } from './collection.svelte';
import { getChatContextId } from '../services/chatContext';

// =============================================================================
// TYPES
// =============================================================================

export type MessageRole = 'user' | 'assistant' | 'system';

export interface ToolResult {
	tool: string;
	executionId?: string; // Unique ID for matching start/result events
	success: boolean;
	data?: unknown;
	error?: string;
	isExecuting?: boolean; // Track if tool is currently executing
}

// Limit persisted receipts to fields that were part of the approved change.
// The returned Homebox entity is authoritative even if it differs from the draft.
function savedFields(params: Record<string, unknown>, data: unknown): string[] {
	if (!data || typeof data !== 'object' || Array.isArray(data)) return [];
	const row = data as Record<string, unknown>;
	const fields: string[] = [];
	for (const [param, key, label] of [
		['purchase_price', 'purchasePrice', 'Purchase price'],
		['quantity', 'quantity', 'Quantity'],
		['name', 'name', 'Name'],
		['description', 'description', 'Description'],

		['manufacturer', 'manufacturer', 'Manufacturer'],

		['model_number', 'modelNumber', 'Model number'],
		['purchase_from', 'purchaseFrom', 'Purchased from'],
		['color', 'color', 'Color'],
		['insured', 'insured', 'Insured'],
		['archived', 'archived', 'Archived'],
	] as const) {
		if (params[param] == null && params[key] == null) continue;
		const value =
			key === 'quantity'
				? ((row.quantity_change as { saved?: number } | undefined)?.saved ?? row[key])
				: key === 'purchasePrice'
					? (row.purchase_price ?? row[key])
					: row[key];
		if (typeof value === 'number' && Number.isFinite(value)) {
			fields.push(
				label +
					' ' +
					value.toLocaleString(undefined, {
						minimumFractionDigits: key === 'purchasePrice' ? 2 : 0,
						maximumFractionDigits: 20,
					})
			);
		} else if (typeof value === 'string' || typeof value === 'boolean') {
			fields.push(label + ' ' + (value === '' ? 'cleared' : String(value)));
		}
	}
	return fields;
}

export interface ExecutedAction {
	savedFields?: string[];
	toolName: string;
	entityName?: string; // Display name of the entity affected (item, location, tag)
	success: boolean;
	error?: string;
	rejected?: boolean; // True if user rejected this action
}

export interface ChatMessage {
	privateContent?: boolean;
	id: string;
	role: MessageRole;
	content: string;
	timestamp: Date;
	isStreaming?: boolean;
	toolResults?: ToolResult[];
	executedActions?: ExecutedAction[];
	tokenUsage?: { prompt: number; completion: number; total: number };
}

// =============================================================================
// CONSTANTS
// =============================================================================

/** Tools that modify tags - used for cache invalidation */
const TAG_TOOLS = new Set(['create_tag', 'update_tag', 'delete_tag']);

/** Tools that modify locations - used for cache invalidation */
const LOCATION_TOOLS = new Set(['create_location', 'update_location', 'delete_location']);

/**
 * Storage schema for localStorage persistence.
 * Includes session_id for backend synchronization.
 */
interface ChatStorageData {
	session_id: string | null;
	messages: Array<ChatMessage & { timestamp: string }>;
}

// =============================================================================
// CHAT STORE CLASS
// =============================================================================

class ChatStore {
	// =========================================================================
	// STATE
	// =========================================================================

	/** All messages in the conversation */
	private _messages = $state<ChatMessage[]>([]);

	/** Whether we're currently receiving a response */
	private _isStreaming = $state(false);

	/** Pending approval requests */
	private _pendingApprovals = $state<PendingApproval[]>([]);

	/** Error message if something went wrong */
	private _error = $state<string | null>(null);

	/** Whether chat feature is enabled */
	private _isEnabled = $state(true);

	// =========================================================================
	// INTERNAL STATE
	// =========================================================================

	/** Counter for generating unique message IDs */
	private messageIdCounter = 0;

	/** Current streaming abort controller */
	private abortController: AbortController | null = null;

	/** ID of the message currently being streamed */
	private streamingMessageId: string | null = null;

	/** Maps executionId -> messageId for in-flight tool executions */
	private pendingTools = new Map<string, string>();

	/** Timeout handles for stuck tool cleanup, keyed by executionId */
	private toolTimeouts = new Map<string, ReturnType<typeof setTimeout>>();

	/** Backend session ID for synchronization */
	private _sessionId: string | null = null;
	private activeScope: string | null = null;
	private scopeGeneration = 0;
	private transientFields = new Set<string>();

	private trackPrivateFields(data: unknown): void {
		if (!data || typeof data !== 'object') return;
		for (const [key, value] of Object.entries(data)) {
			if (
				['notes', 'serialNumber', 'serial_number'].includes(key) &&
				typeof value === 'string' &&
				value
			)
				this.transientFields.add(value);
			else this.trackPrivateFields(value);
		}
	}

	// =========================================================================
	// CONSTRUCTOR
	// =========================================================================

	constructor() {
		// Load persisted messages from localStorage on initialization
		// Guard against SSR/test contexts where localStorage is unavailable
		// Storage is loaded only after bootstrap establishes the verified user/group scope.
	}

	/** localStorage key for persisting chat data */
	private storageKey(): string | null {
		if (!browser || !authStore.contextId || !collectionStore.selectedId) return null;
		return `hbc-chat-messages:${authStore.contextId}:${getChatContextId()}:${collectionStore.selectedId}`;
	}

	private ensureScope(): void {
		const scope = this.storageKey();
		if (!scope || scope === this.activeScope) return;
		this.abortController?.abort();
		this.scopeGeneration++;
		this.activeScope = scope;
		this.transientFields.clear();
		this._messages = [];
		this._pendingApprovals = [];
		this._sessionId = null;
		this.hasValidatedSession = false;
		for (const timeout of this.toolTimeouts.values()) clearTimeout(timeout);
		this.toolTimeouts.clear();
		this.pendingTools.clear();
	}

	// =========================================================================
	// PERSISTENCE
	// =========================================================================

	/**
	 * Load messages and session ID from localStorage on initialization.
	 * Handles Date deserialization and syncs the message ID counter.
	 * Supports migration from old schema (array) to new schema (object with session_id).
	 */
	private loadFromStorage(): void {
		try {
			const key = this.storageKey();
			if (!key) return;
			const stored = localStorage.getItem(key);
			if (!stored) return;

			const parsed = JSON.parse(stored);

			// Handle migration from old schema (plain array) to new schema (object)
			let messages: Array<ChatMessage & { timestamp: string }>;
			if (Array.isArray(parsed)) {
				// Old schema: just an array of messages, no session_id
				messages = parsed;
				this._sessionId = null;
				log.debug('Migrating from old storage schema (no session_id)');
			} else if (parsed && typeof parsed === 'object' && 'messages' in parsed) {
				// New schema: { session_id, messages }
				const data = parsed as ChatStorageData;
				messages = data.messages;
				this._sessionId = data.session_id;
			} else {
				log.warn('Unknown storage schema, clearing');
				this.clearStorage();
				return;
			}

			if (!Array.isArray(messages) || messages.length === 0) return;

			// Deserialize timestamps and ensure clean state
			this._messages = messages.map((msg) => ({
				...msg,
				timestamp: new Date(msg.timestamp),
				isStreaming: false, // Never restore streaming state
			}));

			// Sync message ID counter to prevent collisions
			// Extract the counter from existing message IDs (format: msg-{counter}-{timestamp})
			let maxCounter = 0;
			for (const msg of this._messages) {
				const match = msg.id.match(/^msg-(\d+)-/);
				if (match) {
					const counter = parseInt(match[1], 10);
					if (counter > maxCounter) maxCounter = counter;
				}
			}
			this.messageIdCounter = maxCounter;

			log.debug(
				`Loaded ${this._messages.length} messages from storage (session_id: ${this._sessionId ?? 'none'})`
			);
		} catch (error) {
			log.warn('Failed to load chat messages from storage:', error);
			// Don't fail silently - clear corrupted data
			this.clearStorage();
		}
	}

	/**
	 * Save messages and session ID to localStorage.
	 * Only saves when not streaming to avoid partial states.
	 */
	private saveToStorage(): void {
		if (this._isStreaming) {
			log.trace('Skipping storage save during streaming');
			return;
		}

		try {
			if (this._messages.length === 0) {
				this.clearStorage();
				return;
			}

			// Note: JSON.stringify automatically converts Date objects to ISO strings,
			// which loadFromStorage() converts back to Date objects on load
			const data = {
				session_id: this._sessionId,
				messages: this.publicMessages(),
			};
			const serialized = JSON.stringify(data);
			const key = this.storageKey();
			if (!key) return;
			localStorage.setItem(key, serialized);
			log.trace(`Saved ${this._messages.length} messages to storage`);
		} catch (error) {
			// Handle quota exceeded or other storage errors gracefully
			log.warn('Failed to save chat messages to storage:', error);
		}
	}

	/**
	 * Clear persisted messages and session ID from localStorage.
	 */
	private clearStorage(): void {
		try {
			const key = this.storageKey();
			if (key) localStorage.removeItem(key);
			this._sessionId = null;
			log.trace('Cleared chat data from storage');
		} catch (error) {
			log.warn('Failed to clear chat storage:', error);
		}
	}

	/** Track if we've already validated session this page load */
	private hasValidatedSession = false;

	/**
	 * Validate session state with backend and handle mismatches.
	 *
	 * Fetches the backend session status and compares the session_id with
	 * the locally stored one. This detects when the backend session was
	 * reset (server restart, TTL expiry) and the frontend has stale messages.
	 *
	 * Behavior:
	 * - If session IDs match: keep local messages (sync confirmed)
	 * - If session ID mismatch: clear local messages (backend was reset)
	 * - If no local session ID but have messages (migration): clear messages
	 * - If no local messages: store backend session ID for future validation
	 *
	 * Should be called once when the chat page mounts.
	 */
	async validateSession(): Promise<void> {
		this.ensureScope();
		const generation = this.scopeGeneration;

		let backendStatus: ChatStatusResponse;
		try {
			backendStatus = await chat.getStatus();
		} catch (error) {
			if (generation !== this.scopeGeneration) return;
			const status = (error as { status?: number })?.status;
			if (status === 401 || status === 403) {
				this.clearStorage();
				this.invalidateContext();
			}
			log.warn('Chat session could not be verified');
			return;
		}
		if (generation !== this.scopeGeneration || this.activeScope !== this.storageKey()) return;
		if (!this.hasValidatedSession && !this._messages.length) this.loadFromStorage();
		this.hasValidatedSession = true;
		const backendSessionId = backendStatus.session_id;

		// Case 1: No local messages - just store the backend session ID in memory
		// It will be persisted to localStorage when the first message is sent
		if (this._messages.length === 0) {
			log.debug(`No local messages, storing backend session ID: ${backendSessionId}`);
			this._sessionId = backendSessionId;
			// Don't call saveToStorage() - it would clear the session ID since messages is empty
			return;
		}

		// Case 2: Local messages exist - check if session IDs match
		if (this._sessionId === backendSessionId) {
			log.debug(
				`Session IDs match (${backendSessionId}), keeping ${this._messages.length} local messages`
			);
			return;
		}

		// Case 3: Session ID mismatch - backend was reset, clear local messages
		log.info(
			`Session ID mismatch (local: ${this._sessionId ?? 'none'}, backend: ${backendSessionId}). ` +
				`Clearing ${this._messages.length} stale local messages.`
		);

		// Clear all pending tool timeouts
		for (const timeoutId of this.toolTimeouts.values()) {
			clearTimeout(timeoutId);
		}
		this.toolTimeouts.clear();
		this.pendingTools.clear();

		// Clear local state and storage
		this.transientFields.clear();
		this._messages = [];
		this._pendingApprovals = [];
		this._error = null;
		this.clearStorage();

		// Store the new session ID in memory - will be persisted with first message
		this._sessionId = backendSessionId;

		log.debug(`Synced to new backend session: ${backendSessionId}`);
	}

	// =========================================================================
	// GETTERS
	// =========================================================================

	get messages(): ChatMessage[] {
		return this._messages;
	}

	get isStreaming(): boolean {
		return this._isStreaming;
	}

	get pendingApprovals(): PendingApproval[] {
		return this._pendingApprovals;
	}

	get error(): string | null {
		return this._error;
	}

	get isEnabled(): boolean {
		return this._isEnabled;
	}

	/** Invalidate in-flight work before another auth/collection scope becomes active. */
	invalidateContext(): void {
		this.abortController?.abort();
		this.abortController = null;
		this.scopeGeneration++;
		this.activeScope = null;
		this.transientFields.clear();
		this._messages = [];
		this._pendingApprovals = [];
		this._isStreaming = false;
		this._sessionId = null;
		this.hasValidatedSession = false;
		for (const timeout of this.toolTimeouts.values()) clearTimeout(timeout);
		this.toolTimeouts.clear();
		this.pendingTools.clear();
	}

	// =========================================================================
	// MESSAGE MANAGEMENT
	// =========================================================================

	/** Generate a unique message ID */
	private generateId(): string {
		return `msg-${++this.messageIdCounter}-${Date.now()}`;
	}

	/** Add a user message */
	private addUserMessage(content: string): ChatMessage {
		const message: ChatMessage = {
			id: this.generateId(),
			role: 'user',
			content,
			timestamp: new Date(),
		};
		this._messages = [...this._messages, message];
		return message;
	}

	/** Add an assistant message (initially empty for streaming) */
	private addAssistantMessage(): ChatMessage {
		const message: ChatMessage = {
			id: this.generateId(),
			role: 'assistant',
			content: '',
			timestamp: new Date(),
			isStreaming: true,
			toolResults: [],
		};
		this._messages = [...this._messages, message];
		this.streamingMessageId = message.id;
		return message;
	}

	/** Update a message by ID */
	private updateMessage(id: string, updates: Partial<ChatMessage>): void {
		this._messages = this._messages.map((msg) => (msg.id === id ? { ...msg, ...updates } : msg));
	}

	/** Append content to the streaming message */
	private appendContent(content: string): void {
		if (!this.streamingMessageId) return;

		this._messages = this._messages.map((msg) =>
			msg.id === this.streamingMessageId ? { ...msg, content: msg.content + content } : msg
		);
	}

	/** Find the index of the last assistant message, or -1 if none exists */
	private findLastAssistantIndex(): number {
		return this._messages.findLastIndex((m) => m.role === 'assistant');
	}

	/** Find the ID of the last assistant message */
	private findLastAssistantMessageId(): string | null {
		const index = this.findLastAssistantIndex();
		return index === -1 ? null : this._messages[index].id;
	}

	/** Extract entity name from approval display info (unified helper) */
	private getEntityName(approval: PendingApproval): string | undefined {
		return approval.display_info?.target_name ?? approval.display_info?.item_name;
	}

	/** Mark a tool as executing (without a result yet) */
	private markToolExecuting(toolName: string, executionId?: string, deadline = 120): void {
		// Determine the target message
		const messageId = this.streamingMessageId ?? this.findLastAssistantMessageId();

		if (!messageId) {
			log.warn(
				`markToolExecuting: No assistant message found for tool '${toolName}' with executionId '${executionId}'`
			);
			return;
		}

		if (!executionId) {
			log.warn(
				`markToolExecuting: No executionId provided for tool '${toolName}' - tool result matching may fail`
			);
		}

		// Track the mapping for reliable result correlation
		if (executionId) {
			this.pendingTools.set(executionId, messageId);

			// Set timeout for cleanup of stuck tools
			const timeoutId = setTimeout(
				() => {
					if (this.pendingTools.has(executionId)) {
						this.handleToolTimeout(executionId, toolName);
					}
				},
				(deadline + 30) * 1000
			);
			this.toolTimeouts.set(executionId, timeoutId);
		}

		// Add tool entry to the message
		this._messages = this._messages.map((msg) =>
			msg.id === messageId
				? {
						...msg,
						toolResults: [
							...(msg.toolResults || []),
							{ tool: toolName, executionId, success: false, isExecuting: true },
						],
					}
				: msg
		);

		log.trace(
			`markToolExecuting: Added tool '${toolName}' (executionId: ${executionId}) to message ${messageId}`
		);
	}

	/** Update an executing tool with its final result */
	private updateToolResult(
		toolName: string,
		executionId: string | undefined,
		result: Omit<ToolResult, 'tool' | 'executionId'>
	): void {
		// Clear timeout for this tool if it exists
		if (executionId) {
			const timeoutId = this.toolTimeouts.get(executionId);
			if (timeoutId) {
				clearTimeout(timeoutId);
				this.toolTimeouts.delete(executionId);
			}
		}

		// Use the pendingTools map for direct lookup (primary method)
		let messageId: string | null = null;
		if (executionId) {
			messageId = this.pendingTools.get(executionId) ?? null;
			if (messageId) {
				this.pendingTools.delete(executionId);
			}
		}

		// Fallback: search messages if not found in map (handles edge cases)
		if (!messageId) {
			log.trace(
				`updateToolResult: executionId '${executionId}' not in pendingTools map, searching messages`
			);
			for (let i = this._messages.length - 1; i >= 0; i--) {
				const msg = this._messages[i];
				if (msg.role !== 'assistant') continue;

				const hasMatch = msg.toolResults?.some((tr) =>
					executionId ? tr.executionId === executionId : tr.tool === toolName && tr.isExecuting
				);
				if (hasMatch) {
					messageId = msg.id;
					break;
				}
			}
		}

		if (!messageId) {
			log.warn(
				`updateToolResult: Could not find message for tool '${toolName}' with executionId '${executionId}'`
			);
			return;
		}

		// Update the tool entry in the message
		this._messages = this._messages.map((msg) => {
			if (msg.id !== messageId) return msg;

			const toolResults = msg.toolResults || [];
			// Match by executionId if available, otherwise fallback to name + isExecuting
			const toolIndex = executionId
				? toolResults.findIndex((tr) => tr.executionId === executionId)
				: toolResults.findIndex((tr) => tr.tool === toolName && tr.isExecuting);

			if (toolIndex === -1) {
				log.warn(
					`updateToolResult: Found message ${messageId} but no matching tool entry for '${toolName}' with executionId '${executionId}'`
				);
				return msg;
			}

			const updatedResults = [...toolResults];
			updatedResults[toolIndex] = { tool: toolName, executionId, ...result, isExecuting: false };

			log.trace(
				`updateToolResult: Updated tool '${toolName}' (executionId: ${executionId}) in message ${messageId} to success=${result.success}`
			);
			return { ...msg, toolResults: updatedResults };
		});
	}

	/** Handle a tool that has timed out without receiving a result */
	private handleToolTimeout(executionId: string, toolName: string): void {
		log.warn(`Tool '${toolName}' timed out (executionId: ${executionId})`);

		// Clean up the timeout handle
		this.toolTimeouts.delete(executionId);

		// Update the tool result to show failure
		this.updateToolResult(toolName, executionId, {
			success: false,
			error: 'Tool execution timed out',
		});
	}

	/**
	 * Auto-reject all pending approvals on the last assistant message.
	 * Called when user sends a new message, which supersedes pending approvals.
	 * This mirrors the backend behavior (auto_reject_all_pending).
	 */
	private autoRejectPendingApprovals(): void {
		if (this._pendingApprovals.length === 0) return;

		log.trace(`Auto-rejecting ${this._pendingApprovals.length} pending approvals`);

		// Find the last assistant message (where approvals were shown)
		const lastAssistantIndex = this.findLastAssistantIndex();
		if (lastAssistantIndex === -1) {
			// No assistant message to attach rejections to, just clear
			this._pendingApprovals = [];
			return;
		}

		// Single iteration: build both actions and text
		const rejectedActionsWithText = this._pendingApprovals.map((approval) => {
			const entityName = this.getEntityName(approval);
			return {
				action: {
					toolName: approval.tool_name,
					entityName,
					success: false,
					rejected: true,
				} as ExecutedAction,
				text: entityName ? `Change dismissed · ${entityName}` : 'Change dismissed',
			};
		});

		const rejectedActions = rejectedActionsWithText.map((r) => r.action);
		const rejectionTexts = rejectedActionsWithText.map((r) => r.text);

		// Add rejected actions and text to the last assistant message
		this._messages = this._messages.map((msg, idx) => {
			if (idx !== lastAssistantIndex) return msg;
			const separator = msg.content ? '\n\n' : '';
			const combinedText = rejectionTexts.join('\n');
			return {
				...msg,
				content: msg.content + separator + combinedText,
				executedActions: [...(msg.executedActions || []), ...rejectedActions],
			};
		});

		// Clear pending approvals
		this._pendingApprovals = [];
	}

	// =========================================================================
	// PUBLIC METHODS
	// =========================================================================

	/**
	 * Send a message and stream the response.
	 */
	sendMessage(content: string): void {
		this.ensureScope();
		if (this._isStreaming) {
			log.warn('Already streaming, ignoring send request');
			return;
		}

		if (!content.trim()) {
			return;
		}

		// Clear any previous error
		this._error = null;

		// Start streaming
		this._isStreaming = true;

		const generation = this.scopeGeneration;
		this.abortController = chat.sendMessage(content, {
			onAccepted: () => {
				if (generation !== this.scopeGeneration) return;
				this.autoRejectPendingApprovals();
				this.addUserMessage(content);
				this.addAssistantMessage();
			},
			onEvent: (event: ChatEvent) => generation === this.scopeGeneration && this.handleEvent(event),
			onError: (error: Error) => generation === this.scopeGeneration && this.handleError(error),
			onComplete: () => generation === this.scopeGeneration && this.handleComplete(),
		});
	}

	/**
	 * Cancel the current streaming request.
	 */
	cancelStreaming(): void {
		if (this.abortController) {
			this.abortController.abort();
			this.abortController = null;
		}

		this.cleanupPendingTools('Cancelled');
		const message = this._messages.find((m) => m.id === this.streamingMessageId);
		if (message) this.appendContent((message.content ? '\n\n' : '') + 'Response stopped.');
		this.handleComplete();
	}

	/**
	 * Clean up all pending tools by marking them as failed with the given error.
	 * Safely snapshots the Map before iterating to avoid modification during iteration.
	 */
	private cleanupPendingTools(errorMessage: string): void {
		if (this.pendingTools.size === 0) return;

		// Snapshot entries to avoid modifying Map during iteration
		const entries = [...this.pendingTools.entries()];

		for (const [executionId, messageId] of entries) {
			// Clear timeout
			const timeoutId = this.toolTimeouts.get(executionId);
			if (timeoutId) {
				clearTimeout(timeoutId);
				this.toolTimeouts.delete(executionId);
			}

			// Find the tool name from the message
			const msg = this._messages.find((m) => m.id === messageId);
			const toolEntry = msg?.toolResults?.find((tr) => tr.executionId === executionId);
			if (toolEntry?.tool) {
				this.updateToolResult(toolEntry.tool, executionId, {
					success: false,
					error: errorMessage,
				});
			} else {
				// Tool entry not found, just remove from pending
				this.pendingTools.delete(executionId);
			}
		}
	}

	/**
	 * Clear all messages and reset state.
	 * Clears both frontend localStorage and backend session.
	 */
	async clearHistory(): Promise<void> {
		try {
			await chat.clearHistory();

			// Clear all pending tool timeouts to prevent memory leaks
			for (const timeoutId of this.toolTimeouts.values()) {
				clearTimeout(timeoutId);
			}
			this.toolTimeouts.clear();
			this.pendingTools.clear();

			this.transientFields.clear();
			this._messages = [];
			this._pendingApprovals = [];
			this._error = null;

			// Clear persisted messages from localStorage (also clears session ID)
			this.clearStorage();

			// Reset validation flag so next page mount can re-fetch session status
			this.hasValidatedSession = false;
		} catch (error) {
			this._error = error instanceof Error ? error.message : 'Failed to clear history';
		}
	}

	/**
	 * Export chat transcript as JSON string.
	 * Returns the user-visible conversation for export/backup.
	 */
	private publicMessages() {
		return this._messages.map((m) => ({
			...m,
			content:
				m.privateContent || (this._isStreaming && this.transientFields.size)
					? '[Private message]'
					: m.content,
			toolResults: undefined,
		}));
	}

	exportTranscript(): string {
		return JSON.stringify(this.publicMessages(), null, 2);
	}

	/**
	 * Get the current message count.
	 * Useful for checking if there are messages to export.
	 */
	get messageCount(): number {
		return this._messages.length;
	}

	/**
	 * Clear the current error state.
	 * Called after displaying an error as a toast notification.
	 */
	clearError(): void {
		this._error = null;
	}

	/**
	 * Expire only idle approvals past their own deadline.
	 * Called when the approval countdown reaches zero.
	 * Marks them as rejected on the last assistant message for visual consistency.
	 */
	clearExpiredApprovals(now: number, processing: ReadonlySet<string>): void {
		const expired = this._pendingApprovals.filter(
			(a) => !processing.has(a.id) && a.expires_at && new Date(a.expires_at).getTime() <= now
		);
		if (!expired.length) return;
		const ids = new Set(expired.map((a) => a.id));

		// Find the last assistant message to attach rejection indicators
		const lastAssistantIndex = this.findLastAssistantIndex();
		if (lastAssistantIndex !== -1) {
			// Single iteration: build both actions and text
			const expiredActionsWithText = expired.map((approval) => {
				const entityName = this.getEntityName(approval);
				return {
					action: {
						toolName: approval.tool_name,
						entityName,
						success: false,
						rejected: true,
					} as ExecutedAction,
					text: entityName ? `Approval expired · ${entityName}` : 'Approval expired',
				};
			});

			const expiredActions = expiredActionsWithText.map((r) => r.action);
			const expirationTexts = expiredActionsWithText.map((r) => r.text);

			this._messages = this._messages.map((msg, idx) => {
				if (idx !== lastAssistantIndex) return msg;
				const separator = msg.content ? '\n\n' : '';
				const combinedText = expirationTexts.join('  \n');
				return {
					...msg,
					content: msg.content + separator + combinedText,
					executedActions: [...(msg.executedActions || []), ...expiredActions],
				};
			});

			// Persist updated messages to localStorage
			this.saveToStorage();
		}

		this._pendingApprovals = this._pendingApprovals.filter((a) => !ids.has(a.id));
	}

	/**
	 * Approve a pending action and track it as an executed action on the last assistant message.
	 *
	 * @param approvalId - ID of the approval to approve
	 * @param modifiedParams - Optional parameters to override the original action parameters
	 */
	async approveAction(approvalId: string, modifiedParams?: Record<string, unknown>): Promise<void> {
		const approval = this._pendingApprovals.find((a) => a.id === approvalId);

		// Guard: approval may have been already processed or expired
		if (!approval) {
			log.warn(`approveAction: Approval ${approvalId} not found - may have already been processed`);
			return;
		}

		const toolName = approval.tool_name;
		// entityName: unified field for all entity types (items, locations, tags)
		const entityName = this.getEntityName(approval);

		try {
			const destructive = approval.display_info?.destructive ?? toolName.startsWith('delete_');
			if (
				destructive &&
				!window.confirm(
					'Permanently delete ' +
						(entityName ?? toolName) +
						'? This can affect dependent records and cannot be undone.'
				)
			)
				return;
			const generation = this.scopeGeneration;
			const result = await chat.approveAction(approvalId, modifiedParams, destructive);
			if (generation !== this.scopeGeneration) return;
			if (result.approval_state === 'pending')
				throw new Error(result.error ?? 'Correct the fields and approve again.');
			this._error = null;
			this._pendingApprovals = this._pendingApprovals.filter((a) => a.id !== approvalId);

			const saved =
				result.success && toolName.startsWith('update_')
					? savedFields({ ...approval.parameters, ...modifiedParams }, result.data)
					: [];
			// Add executed action to the last assistant message
			const outcome = result.data as
				{ status?: string; id?: string; name?: string; message?: string } | undefined;
			const uncertain = [
				'outcome_unknown',
				'created_incomplete',
				'partial',
				'in_progress',
			].includes(outcome?.status ?? '');
			const guidance = uncertain
				? [
						outcome?.status,
						outcome?.id,
						result.error || outcome?.message,
						'Verify Homebox. Do not repeat.',
					]
						.filter(Boolean)
						.join(' · ')
				: result.error;
			const executedAction: ExecutedAction = {
				toolName,
				entityName: (result.success && outcome?.name) || entityName,
				savedFields: saved,
				success: result.success,
				error: result.success ? undefined : guidance,
			};

			// Find last assistant message to attach the executed action
			const lastAssistantIndex = this.findLastAssistantIndex();
			if (lastAssistantIndex === -1) {
				log.warn('approveAction: No assistant message to attach executed action to');
				return;
			}

			// Single pass: add executed action AND append confirmation text if provided
			const updatedMessages = this._messages.map((msg, idx) => {
				if (idx !== lastAssistantIndex) return msg;

				// Build updates for the last assistant message
				const updates: Partial<ChatMessage> = {
					executedActions: [...(msg.executedActions || []), executedAction],
				};

				// Append confirmation text to existing content
				if (result.success && result.confirmation && !saved.length) {
					const separator = msg.content ? '\n\n' : '';
					updates.content = msg.content + separator + result.confirmation;
				}

				return { ...msg, ...updates };
			});

			// Single reactive update
			this._messages = updatedMessages;

			// Persist updated messages to localStorage
			this.saveToStorage();

			// Refresh caches if needed based on the tool that was executed
			if (result.success) {
				await this.refreshCachesForTool(toolName);
			}
		} catch (error) {
			this._error = error instanceof Error ? error.message : 'Failed to approve action';
			throw error; // Re-throw to allow caller to handle (e.g., bulk operations)
		}
	}

	/**
	 * Refresh frontend caches based on the tool that was executed.
	 * This ensures the UI reflects changes made by approved tool actions.
	 */
	private async refreshCachesForTool(toolName: string): Promise<void> {
		try {
			// Refresh tags cache when tags are created/updated/deleted
			if (TAG_TOOLS.has(toolName)) {
				log.debug(`Refreshing tags cache after ${toolName}`);
				await tagStore.fetchTags(true); // force refresh
			}

			// Refresh locations cache when locations are created/updated/deleted
			if (LOCATION_TOOLS.has(toolName)) {
				log.debug(`Refreshing locations cache after ${toolName}`);
				await locationNavigator.loadTree(); // reloads tree and flat list
			}
		} catch (error) {
			// Don't fail the approval if cache refresh fails - just log it
			log.warn(`Failed to refresh caches after ${toolName}:`, error);
		}
	}

	/**
	 * Reject a pending action and track it as rejected on the last assistant message.
	 */
	async rejectAction(approvalId: string): Promise<void> {
		const approval = this._pendingApprovals.find((a) => a.id === approvalId);

		// Guard: approval may have been already processed or expired
		if (!approval) {
			log.warn(`rejectAction: Approval ${approvalId} not found - may have already been processed`);
			return;
		}

		const toolName = approval.tool_name;
		// entityName: unified field for all entity types (items, locations, tags)
		const entityName = this.getEntityName(approval);

		try {
			await chat.rejectAction(approvalId);
			this._pendingApprovals = this._pendingApprovals.filter((a) => a.id !== approvalId);

			// Track rejection on the last assistant message
			const rejectedAction: ExecutedAction = {
				toolName,
				entityName,
				success: false,
				rejected: true,
			};

			const lastAssistantIndex = this.findLastAssistantIndex();
			if (lastAssistantIndex === -1) {
				log.warn('rejectAction: No assistant message to attach rejected action to');
				return;
			}

			// Generate rejection confirmation text (similar to approved actions)
			const rejectionText = entityName ? `Change rejected · ${entityName}` : 'Change rejected';

			this._messages = this._messages.map((msg, idx) => {
				if (idx !== lastAssistantIndex) return msg;
				// Append rejection text to content
				const separator = msg.content ? '\n\n' : '';
				return {
					...msg,
					content: msg.content + separator + rejectionText,
					executedActions: [...(msg.executedActions || []), rejectedAction],
				};
			});

			// Persist updated messages to localStorage
			this.saveToStorage();
		} catch (error) {
			this._error = error instanceof Error ? error.message : 'Failed to reject action';
			throw error; // Re-throw to allow caller to handle (e.g., bulk operations)
		}
	}

	/**
	 * Refresh pending approvals from the server.
	 */
	async refreshPendingApprovals(): Promise<void> {
		try {
			this._pendingApprovals = await chat.getPendingApprovals();
		} catch (error) {
			log.error(
				'Failed to refresh pending approvals',
				error instanceof Error ? error : new Error(String(error))
			);
		}
	}

	/**
	 * Check if chat is enabled on the server.
	 */
	async checkEnabled(): Promise<boolean> {
		try {
			const health = await chat.getChatHealth();
			this._isEnabled = health.chat_enabled;
			return health.chat_enabled;
		} catch {
			this._isEnabled = false;
			return false;
		}
	}

	// =========================================================================
	// EVENT HANDLERS
	// =========================================================================

	private handleEvent(event: ChatEvent): void {
		if (
			event.type === 'tool_start' ||
			event.type === 'tool_result' ||
			event.type === 'approval_required'
		)
			this.trackPrivateFields(event.data);

		switch (event.type) {
			case 'text':
				this.appendContent(event.data.content);
				break;

			case 'tool_start':
				// Mark tool as executing to show loading indicator
				this.markToolExecuting(
					event.data.tool,
					event.data.execution_id,
					event.data.timeout_seconds
				);
				break;

			case 'tool_result':
				// Update the executing tool with final result
				this.updateToolResult(event.data.tool, event.data.execution_id, {
					success: event.data.result.success,
					data: event.data.result.data,
					error: event.data.result.error,
				});
				break;

			case 'approval_required':
				this._pendingApprovals = [
					...this._pendingApprovals,
					{
						id: event.data.id,
						tool_name: event.data.tool,
						parameters: event.data.params,
						display_info: event.data.display_info,
						created_at: new Date().toISOString(),
						expires_at: event.data.expires_at,
						is_expired: false,
					},
				];
				break;

			case 'error':
				this._error = event.data.message;
				break;

			case 'usage':
				// Update the streaming message with token usage
				if (this.streamingMessageId) {
					this.updateMessage(this.streamingMessageId, {
						tokenUsage: {
							prompt: event.data.prompt_tokens,
							completion: event.data.completion_tokens,
							total: event.data.total_tokens,
						},
					});
				}
				break;

			case 'done':
				log.trace('Done event received');
				// Handled by onComplete callback
				break;
		}
	}

	private handleError(error: Error): void {
		this._error = error.message;

		// Clean up any in-flight tools
		this.cleanupPendingTools('Connection error');

		// Remove empty assistant message on early failure
		if (this.streamingMessageId) {
			const msg = this._messages.find((m) => m.id === this.streamingMessageId);
			if (msg && !msg.content && (!msg.toolResults || msg.toolResults.length === 0)) {
				this._messages = this._messages.filter((m) => m.id !== this.streamingMessageId);
			}
		}

		this.handleComplete();
	}

	private handleComplete(): void {
		this._isStreaming = false;
		this.abortController = null;

		// Clean up any tools that started but never received results
		// This can happen if the stream ends unexpectedly or a tool_result event is dropped
		if (this.pendingTools.size > 0) {
			log.warn(
				`Stream completed with ${this.pendingTools.size} pending tool(s) - marking as incomplete`
			);
			this.cleanupPendingTools('Stream ended without result');
		}

		// Mark streaming message as complete and log the final message
		if (this.streamingMessageId) {
			this.updateMessage(this.streamingMessageId, { isStreaming: false });
			this.streamingMessageId = null;
		}

		// Keep private answers visible this session without persisting echoes in prose.
		if (this.transientFields.size) {
			const values = [...this.transientFields];
			for (const message of this._messages) {
				if (values.some((value) => message.content.includes(value))) message.privateContent = true;
			}
			this.transientFields.clear();
		}

		// Persist messages to localStorage after streaming completes
		this.saveToStorage();
	}
}

// =============================================================================
// SINGLETON EXPORT
// =============================================================================

export const chatStore = new ChatStore();
