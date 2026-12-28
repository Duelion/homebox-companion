/**
 * Chat API client for conversational assistant
 *
 * Provides streaming chat via Server-Sent Events (SSE) and
 * approval management for write actions.
 */

import { authStore } from '../stores/auth.svelte';
import { abortSignalAny } from '../utils/abortSignal';
import { ApiError, request, promoteConfiguredKeyFailure } from './client';
import { chatLogger as log } from '../utils/logger';
import { buildApiHeaders } from './client';
import { chatContextHeader } from '../services/chatContext';

const BASE_URL = '/api';

// =============================================================================
// TYPES
// =============================================================================

export type ChatEventType =
	'text' | 'tool_start' | 'tool_result' | 'approval_required' | 'error' | 'usage' | 'done';

export interface ChatTextEvent {
	type: 'text';
	data: { content: string };
}

export interface ChatToolStartEvent {
	type: 'tool_start';
	data: {
		tool: string;
		execution_id?: string;
		timeout_seconds?: number;
		params: Record<string, unknown>;
	};
}

export interface ChatToolResultEvent {
	type: 'tool_result';
	data: {
		tool: string;
		execution_id?: string;
		result: { success: boolean; data?: unknown; error?: string };
	};
}

export interface ApprovalDisplayInfo {
	current_quantity?: number;
	destructive?: boolean;
	generic?: boolean;
	summary?: string;
	editable_fields?: string[];
	target_name?: string; // Unified target name for all action types (item, location, tag)
	item_name?: string; // Kept for backward compatibility with item operations
	asset_id?: string;
	location?: string;
	action_type?: 'delete' | 'create' | 'update';
}

export interface ChatApprovalEvent {
	type: 'approval_required';
	data: {
		id: string;
		tool: string;
		params: Record<string, unknown>;
		display_info?: ApprovalDisplayInfo;
		expires_at: string | null;
	};
}

export interface ChatErrorEvent {
	type: 'error';
	data: { message: string; code?: string };
}

export interface ChatUsageEvent {
	type: 'usage';
	data: { prompt_tokens: number; completion_tokens: number; total_tokens: number };
}

export interface ChatDoneEvent {
	type: 'done';
	data: Record<string, never>;
}

export type ChatEvent =
	| ChatTextEvent
	| ChatToolStartEvent
	| ChatToolResultEvent
	| ChatApprovalEvent
	| ChatErrorEvent
	| ChatUsageEvent
	| ChatDoneEvent;

export interface PendingApproval {
	id: string;
	tool_name: string;
	parameters: Record<string, unknown>;
	display_info?: ApprovalDisplayInfo;
	created_at: string;
	expires_at: string | null;
	is_expired: boolean;
}

export interface ChatHealthResponse {
	status: string;
	chat_enabled: boolean;
	max_history: number;
	approval_timeout_seconds: number;
}

/**
 * Session status for frontend synchronization.
 * Used to detect when backend session was reset.
 */
export interface ChatStatusResponse {
	session_id: string;
	message_count: number;
}

// =============================================================================
// SSE STREAMING
// =============================================================================

export interface SendMessageOptions {
	/** Called after the server accepts the message, before stream events. */
	onAccepted?: () => void;
	onEvent?: (event: ChatEvent) => void;
	onError?: (error: Error) => void;
	onComplete?: () => void;
	signal?: AbortSignal;
}

/**
 * Send a chat message and receive streaming SSE events.
 *
 * Uses fetch with ReadableStream for SSE parsing instead of EventSource
 * because EventSource doesn't support POST or custom headers.
 *
 * Handles 401 responses and auth-related SSE errors by triggering the
 * session expired modal.
 *
 * @param message - The user's message
 * @param options - Callbacks for events, errors, and completion
 * @returns AbortController to cancel the request
 */
export function sendMessage(message: string, options: SendMessageOptions = {}): AbortController {
	const controller = new AbortController();
	// Use abortSignalAny for browser compatibility (AbortSignal.any not in older Safari/Chrome)
	const signal = options.signal
		? abortSignalAny([options.signal, controller.signal])
		: controller.signal;

	// Run async operation
	void (async () => {
		// TRACE: Log request start with timing
		const startTime = performance.now();
		try {
			const headers = buildApiHeaders({
				'Content-Type': 'application/json',
				'X-Companion-Request': '1',
				...chatContextHeader(),
			});

			// Build request body with optional approval context
			const requestBody = { message };

			const response = await fetch(`${BASE_URL}/chat/messages`, {
				method: 'POST',
				headers,
				body: JSON.stringify(requestBody),
				signal,
			});

			// TRACE: Log response received
			log.trace(`SSE stream started after ${(performance.now() - startTime).toFixed(0)}ms`);

			if (!response.ok) {
				const data = await response.json().catch(() => null);
				const message = typeof data?.detail === 'string' ? data.detail : 'Chat request failed';
				if (response.status === 401 && authStore.isLegacy) authStore.markSessionExpired();
				promoteConfiguredKeyFailure(response.status, data, message);
				throw new ApiError(response.status, message, data);
			}

			if (!response.body) {
				throw new Error('No response body');
			}

			if (signal.aborted) return;
			options.onAccepted?.();

			// Parse SSE stream
			const reader = response.body.getReader();
			const decoder = new TextDecoder();
			let buffer = '';

			log.debug('Starting SSE stream parsing');
			let receivedDone = false;
			// Track current event type across chunk boundaries
			// SSE format: event: <type>\ndata: <json>\n\n
			// If chunk boundary falls between event: and data: lines,
			// we need to remember the event type for the next chunk
			let currentEvent: ChatEventType | null = null;
			while (true) {
				const { done, value } = await reader.read();
				if (done) {
					log.debug('SSE stream ended', { receivedDone });
					// Ensure onComplete is called even if no explicit 'done' event was received
					if (!receivedDone) {
						options.onComplete?.();
					}
					break;
				}

				buffer += decoder.decode(value, { stream: true });
				const lines = buffer.split('\n');
				buffer = lines.pop() || ''; // Keep incomplete line in buffer
				for (const line of lines) {
					if (line.startsWith('event: ')) {
						currentEvent = line.slice(7).trim() as ChatEventType;
					} else if (line.startsWith('data: ') && currentEvent) {
						const rawData = line.slice(6);

						try {
							const data = JSON.parse(rawData);
							const event: ChatEvent = { type: currentEvent, data } as ChatEvent;

							// Only log non-text events to avoid per-chunk spam
							if (currentEvent !== 'text') {
								log.debug('SSE event:', {
									type: currentEvent,
								});
							}

							// Check for auth-related error events from the backend
							if (currentEvent === 'error') {
								const authFailure = ['AUTH_FAILED', 'LEGACY_SESSION_EXPIRED'].includes(data.code);
								if (authFailure && authStore.isLegacy) authStore.markSessionExpired();
								const status = authFailure
									? 401
									: ['HOMEBOX_UNAVAILABLE', 'HOMEBOX_TIMEOUT'].includes(data.code)
										? 503
										: [
													'HOMEBOX_API_KEY_REJECTED',
													'HOMEBOX_API_KEY_INVALID_CONFIG',
													'HOMEBOX_ERROR',
											  ].includes(data.code)
											? 502
											: 0;
								promoteConfiguredKeyFailure(
									status,
									{ ...data, detail: data.message },
									'Homebox connection failed'
								);
							}

							options.onEvent?.(event);

							if (currentEvent === 'done') {
								receivedDone = true;
								const totalTime = (performance.now() - startTime).toFixed(0);
								log.debug('SSE done event received');
								log.trace(`Total chat request completed in ${totalTime}ms`);
								options.onComplete?.();
							}
						} catch {
							log.warn('Failed to parse SSE data');
						}
						currentEvent = null;
					}
				}
			}
		} catch (error) {
			if (error instanceof Error && error.name === 'AbortError') {
				log.debug('SSE request was cancelled');
				// Request was cancelled, don't report as error
				return;
			}
			log.error('SSE stream error:', error instanceof Error ? error : new Error(String(error)));
			options.onError?.(error instanceof Error ? error : new Error(String(error)));
		}
	})();

	return controller;
}

// =============================================================================
// APPROVAL MANAGEMENT
// =============================================================================

/**
 * Get all pending approval requests.
 */
export async function getPendingApprovals(): Promise<PendingApproval[]> {
	log.debug('Fetching pending approvals');
	const data = await request<{ approvals: PendingApproval[] }>('/chat/pending', {
		headers: chatContextHeader(),
	});
	log.debug(`Received ${data.approvals.length} pending approvals`);
	return data.approvals;
}

interface ApprovalResult {
	approval_state: 'consumed' | 'pending' | 'unavailable';
	success: boolean;
	confirmation?: string;
	error?: string;
	data?: unknown;
}

/**
 * Approve a pending action, optionally with modified parameters.
 *
 * @param approvalId - ID of the approval to approve
 * @param modifiedParams - Optional parameters to override the original action parameters
 */
export async function approveAction(
	approvalId: string,
	modifiedParams?: Record<string, unknown>,
	confirmDelete = false
): Promise<ApprovalResult> {
	const headers = chatContextHeader();
	try {
		return await request<ApprovalResult>('/chat/approve/' + approvalId, {
			method: 'POST',
			skipAuthRetry: true,
			headers,
			body: JSON.stringify({
				parameters: modifiedParams,
				confirm_delete: confirmDelete || undefined,
			}),
		});
	} catch {
		// A disconnected POST may already have committed. Never resubmit a write automatically.
		for (const delay of [0, 250, 500, 1000, 2000, 2000]) {
			if (delay) await new Promise((resolve) => setTimeout(resolve, delay));
			try {
				const status = await request<ApprovalResult>('/chat/approvals/' + approvalId, { headers });
				if ((status.data as { status?: string } | undefined)?.status !== 'in_progress')
					return status;
			} catch {
				// A busy or disconnected server may still be committing this request.
			}
		}
		return {
			approval_state: 'unavailable',
			success: false,
			error:
				'Could not confirm completion. Verify Homebox before making another change. Do not repeat.',
		};
	}
}

/**
 * Reject a pending action.
 */
export async function rejectAction(
	approvalId: string
): Promise<{ success: boolean; message?: string }> {
	log.info(`Rejecting action: ${approvalId}`);
	return request<{ success: boolean; message?: string }>(`/chat/reject/${approvalId}`, {
		method: 'POST',
		headers: chatContextHeader(),
	});
}

/**
 * Clear conversation history.
 */
export async function clearHistory(): Promise<void> {
	log.info('Clearing chat history');
	await request<void>('/chat/history', {
		method: 'DELETE',
		headers: chatContextHeader(),
	});
	log.success('Chat history cleared');
}

/**
 * Get chat health status.
 */
export async function getChatHealth(): Promise<ChatHealthResponse> {
	log.debug('Checking chat health');
	return request<ChatHealthResponse>('/chat/health', { headers: chatContextHeader() });
}

/**
 * Get session status for frontend synchronization.
 *
 * Returns the session ID and message count so the frontend can detect
 * when the backend session has been reset (server restart, TTL expiry).
 */
export async function getStatus(): Promise<ChatStatusResponse> {
	log.debug('Fetching session status');
	return request<ChatStatusResponse>('/chat/status', { headers: chatContextHeader() });
}

// =============================================================================
// NAMESPACE EXPORT
// =============================================================================

export const chat = {
	sendMessage,
	getPendingApprovals,
	approveAction,
	rejectAction,
	clearHistory,
	getChatHealth,
	getStatus,
};
