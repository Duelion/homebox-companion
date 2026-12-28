<script lang="ts">
	/**
	 * ChatMessage - Displays a single chat message bubble
	 *
	 * User messages are right-aligned with primary color.
	 * Assistant messages are left-aligned with surface color.
	 * Shows approval badge inside the bubble when there are pending actions.
	 * Groups tools and executed actions with counters (x2, x3, etc.).
	 */
	import { onDestroy } from 'svelte';
	import TriangleAlert from '@lucide/svelte/icons/triangle-alert';
	import ChevronRight from '@lucide/svelte/icons/chevron-right';
	import Check from '@lucide/svelte/icons/check';
	import Copy from '@lucide/svelte/icons/copy';
	import type { ChatMessage as ChatMessageType, ToolResult } from '../stores/chat.svelte';
	import { renderMarkdown } from '../markdown';
	import { chatLogger } from '../utils/logger';

	interface Props {
		message: ChatMessageType;
		pendingApprovalCount?: number;
		onOpenApprovals?: () => void;
	}

	let { message, pendingApprovalCount = 0, onOpenApprovals }: Props = $props();

	const isUser = $derived(message.role === 'user');
	const hasToolResults = $derived(message.toolResults && message.toolResults.length > 0);
	const hasExecutedActions = $derived(
		message.executedActions && message.executedActions.length > 0
	);
	const receipts = $derived(
		message.executedActions?.filter((action) => action.success && action.savedFields?.length) ?? []
	);
	const showApprovalBadge = $derived(!isUser && pendingApprovalCount > 0);

	// Track timeout for cleanup on component destroy
	let copyTimeoutId: ReturnType<typeof setTimeout> | null = null;

	// Total tool count for unified display (read-only + executed)
	const totalToolCount = $derived(
		(message.toolResults?.length ?? 0) + (message.executedActions?.length ?? 0)
	);

	// Group tool results by tool name with count
	interface GroupedTool {
		toolName: string;
		count: number;
		success: boolean;
		isExecuting: boolean;
	}

	const groupedToolResults = $derived.by(() => {
		if (!message.toolResults || message.toolResults.length === 0) return [];

		// eslint-disable-next-line svelte/prefer-svelte-reactivity -- local variable in pure derivation
		const groups = new Map<string, { count: number; results: ToolResult[] }>();
		for (const result of message.toolResults) {
			const existing = groups.get(result.tool);
			if (existing) {
				existing.count++;
				existing.results.push(result);
			} else {
				groups.set(result.tool, { count: 1, results: [result] });
			}
		}

		const grouped: GroupedTool[] = [];
		for (const [toolName, { count, results }] of groups) {
			// Tool is executing if any instance is executing
			const isExecuting = results.some((r) => r.isExecuting);
			// Tool is successful if all completed instances are successful
			const completedResults = results.filter((r) => !r.isExecuting);
			const success = completedResults.length > 0 && completedResults.every((r) => r.success);
			grouped.push({ toolName, count, success, isExecuting });
		}
		return grouped;
	});

	// Group executed actions by tool name with count
	// Show entity names when available, group only when missing
	interface GroupedAction {
		toolName: string;
		entityName?: string;
		successCount: number;
		failCount: number;
		rejectCount: number;
	}

	const groupedExecutedActions = $derived.by(() => {
		if (!message.executedActions || message.executedActions.length === 0) return [];

		// eslint-disable-next-line svelte/prefer-svelte-reactivity -- local variable in pure derivation
		const groups = new Map<
			string,
			{ entityName?: string; successCount: number; failCount: number; rejectCount: number }
		>();
		for (const action of message.executedActions) {
			// Group by tool name + entity name (or just tool name if no entity)
			// Trim to handle empty/whitespace-only entity names
			const groupKey = action.entityName?.trim()
				? `${action.toolName}::${action.entityName}`
				: action.toolName;
			const existing = groups.get(groupKey);
			if (existing) {
				if (action.rejected) existing.rejectCount++;
				else if (action.success) existing.successCount++;
				else existing.failCount++;
			} else {
				groups.set(groupKey, {
					entityName: action.entityName,
					successCount: action.rejected ? 0 : action.success ? 1 : 0,
					failCount: action.rejected ? 0 : action.success ? 0 : 1,
					rejectCount: action.rejected ? 1 : 0,
				});
			}
		}

		const grouped: GroupedAction[] = [];
		for (const [groupKey, { entityName, successCount, failCount, rejectCount }] of groups) {
			// Extract tool name from the group key
			const toolName = groupKey.includes('::') ? groupKey.split('::')[0] : groupKey;
			grouped.push({
				toolName,
				entityName,
				successCount,
				failCount,
				rejectCount,
			});
		}
		return grouped;
	});

	// Executed action stats for fallback display
	const executedActionStats = $derived.by(() => {
		if (!message.executedActions || message.executedActions.length === 0) {
			return { total: 0, success: 0, rejected: 0, allSuccess: true };
		}
		const total = message.executedActions.length;
		const success = message.executedActions.filter((a) => a.success && !a.rejected).length;
		const rejected = message.executedActions.filter((a) => a.rejected).length;
		return { total, success, rejected, allSuccess: success === total };
	});

	// Copy button state
	let copySuccess = $state(false);

	async function handleCopy() {
		if (!message.content) return;
		try {
			const saved = receipts.map((action) =>
				[`Saved · ${action.entityName || action.toolName}`, ...action.savedFields!].join('\n')
			);
			await navigator.clipboard.writeText([message.content, ...saved].join('\n\n'));
			copySuccess = true;
			// Clear any existing timeout and set new one
			if (copyTimeoutId) clearTimeout(copyTimeoutId);
			copyTimeoutId = setTimeout(() => {
				copySuccess = false;
				copyTimeoutId = null;
			}, 2000);
		} catch (error) {
			chatLogger.error('Copy failed:', error);
		}
	}

	// Cleanup timeout on component destroy to prevent memory leaks
	onDestroy(() => {
		if (copyTimeoutId) clearTimeout(copyTimeoutId);
	});

	// Memoized markdown rendering with GFM support and sanitization
	const renderedContent = $derived.by(() => {
		if (isUser || !message.content) return '';
		try {
			return renderMarkdown(message.content);
		} catch (error) {
			chatLogger.error('Markdown render failed:', error);
			return null; // Render failures through Svelte's escaped text interpolation.
		}
	});

	// Badge style variants for consistent styling across tool and action badges
	type BadgeVariant = 'success' | 'error' | 'warning' | 'primary';
	const badgeStyles: Record<BadgeVariant, string> = {
		success: 'border-success-500/30 bg-success-500/15 text-success-500',
		error: 'border-error-500/30 bg-error-500/15 text-error-500',
		warning: 'border-warning-500/30 bg-warning-500/15 text-warning-500',
		primary: 'border-primary-500/30 bg-primary-500/15 text-primary-500',
	};

	/** Get badge style classes for a tool result */
	function getToolBadgeVariant(group: GroupedTool): BadgeVariant {
		if (group.isExecuting) return 'primary';
		return group.success ? 'success' : 'error';
	}
</script>

<div
	class="group flex max-w-[80%] flex-col {isUser ? 'items-end self-end' : 'items-start self-start'}"
>
	<div class="relative">
		<div
			class="chat-bubble {isUser
				? 'chat-bubble-user rounded-br bg-linear-to-br/srgb from-primary-600 to-primary-500 text-neutral-100 shadow-primary-glow-sm'
				: 'rounded-bl border border-neutral-700/50 bg-neutral-800/80 text-neutral-200 backdrop-blur-sm'} {message.isStreaming
				? 'streaming-glow'
				: ''}"
		>
			{#if receipts.length && message.content}
				<p class="mb-1 text-caption text-neutral-400">Original proposal</p>
			{/if}
			{#if message.content}
				{#if isUser}
					<p class="m-0 whitespace-pre-wrap">{message.content}</p>
				{:else if renderedContent === null}
					<p class="m-0 whitespace-pre-wrap">{message.content}</p>
				{:else}
					<!-- eslint-disable-next-line svelte/no-at-html-tags -- Successfully sanitized Markdown only -->
					<div class="markdown-content">{@html renderedContent}</div>
				{/if}
			{:else if hasExecutedActions && !message.isStreaming}
				<!-- Fallback summary when no content but has executed actions -->
				<p class="m-0 text-neutral-300">
					{#if executedActionStats.allSuccess && executedActionStats.rejected === 0}
						<span class="font-bold text-success-500">✓</span> Completed {executedActionStats.total} action{executedActionStats.total !==
						1
							? 's'
							: ''} successfully
					{:else if executedActionStats.rejected > 0 && executedActionStats.success === 0}
						<span class="font-bold text-warning-500">⊘</span> Rejected {executedActionStats.rejected}
						action{executedActionStats.rejected !== 1 ? 's' : ''}
					{:else}
						{executedActionStats.success} completed{executedActionStats.rejected > 0
							? `, ${executedActionStats.rejected} rejected`
							: ''}
					{/if}
				</p>
			{/if}

			{#each message.executedActions ?? [] as action (action)}
				{#if !action.success && !action.rejected && action.error}
					<p role="alert" class="mt-2 text-body-sm wrap-anywhere text-warning-300">
						<strong>{action.entityName || action.toolName}</strong> · {action.error}
					</p>
				{/if}
			{/each}
			{#each receipts as receipt (receipt)}
				<div
					class="mt-2 rounded-lg border border-success-500/30 bg-success-500/10 px-3 py-2 text-body-sm wrap-anywhere"
				>
					<strong class="text-success-300">Saved · {receipt.entityName || receipt.toolName}</strong>
					{#each receipt.savedFields ?? [] as field (field)}
						<p class="tabular-nums">{field}</p>
					{/each}
				</div>
			{/each}

			<!-- Approval Required Badge (inside bubble, below text) -->
			{#if showApprovalBadge}
				<button
					type="button"
					class="chat-approval-badge approval-badge border-warning-500/40 bg-warning-500/15 text-warning-500 hover:border-warning-500/60 hover:bg-warning-500/20"
					onclick={onOpenApprovals}
				>
					<div class="flex size-5 items-center justify-center rounded-md bg-warning-500/20">
						<TriangleAlert size={12} />
					</div>
					<span class="flex-1">
						{pendingApprovalCount}
						{pendingApprovalCount === 1 ? 'action requires' : 'actions require'} approval
					</span>
					<ChevronRight class="opacity-70" size={14} />
				</button>
			{/if}

			{#if message.isStreaming}
				<div class="flex justify-center gap-1 px-2 py-1">
					<span class="typing-dot"></span>
					<span class="typing-dot animation-delay-160"></span>
					<span class="typing-dot animation-delay-320"></span>
				</div>
			{/if}

			{#if hasToolResults || hasExecutedActions}
				<details class="tool-accordion group/tools chat-tools-section">
					<summary class="chat-tools-summary">
						<span class="transform transition-transform group-open/tools:rotate-90">›</span>
						Used {totalToolCount} tool{totalToolCount > 1 ? 's' : ''}
					</summary>
					<div class="chat-tools-grid">
						<!-- Read-only tool badges -->
						{#each groupedToolResults as group (group.toolName)}
							<div class="chat-tool-badge {badgeStyles[getToolBadgeVariant(group)]}">
								{#if group.isExecuting}
									<span class="tool-spinner"></span>
								{:else}
									<span class="font-bold">{group.success ? '✓' : '✗'}</span>
								{/if}
								<span class="font-mono">{group.toolName}</span>
								{#if group.count > 1}
									<span class="opacity-70">×{group.count}</span>
								{/if}
							</div>
						{/each}
						<!-- Executed action badges -->
						{#each groupedExecutedActions as action (action.toolName + (action.entityName || ''))}
							{const hasSuccess = $derived(action.successCount > 0)}
							{const hasFail = $derived(action.failCount > 0)}
							{const hasReject = $derived(action.rejectCount > 0)}
							{const displayText = $derived(
								action.entityName ? `${action.toolName}: ${action.entityName}` : action.toolName
							)}
							<!-- Show success badge if any succeeded -->
							{#if hasSuccess}
								<div class="chat-tool-badge {badgeStyles.success}">
									<span class="font-bold">✓</span>
									<span class="font-mono">{displayText}</span>
									{#if action.successCount > 1}
										<span class="opacity-70">×{action.successCount}</span>
									{/if}
								</div>
							{/if}
							<!-- Show fail badge if any failed -->
							{#if hasFail}
								<div class="chat-tool-badge {badgeStyles.error}">
									<span class="font-bold">✗</span>
									<span class="font-mono">{displayText}</span>
									{#if action.failCount > 1}
										<span class="opacity-70">×{action.failCount}</span>
									{/if}
								</div>
							{/if}
							<!-- Show rejected badge if any rejected -->
							{#if hasReject}
								<div class="chat-tool-badge {badgeStyles.warning}">
									<span class="font-bold">⊘</span>
									<span class="font-mono">{displayText}</span>
									{#if action.rejectCount > 1}
										<span class="opacity-70">×{action.rejectCount}</span>
									{/if}
								</div>
							{/if}
						{/each}
					</div>
				</details>
			{/if}
		</div>

		<!-- Copy button (appears on hover for all messages) -->
		{#if message.content && !message.isStreaming}
			<button
				class="absolute -top-1 rounded-md p-1.5 backdrop-blur-sm transition-all group-hover:opacity-100 focus-visible:opacity-100 [@media(hover:hover)]:opacity-0 {isUser
					? '-right-1 bg-primary-700/80 text-primary-200 hover:bg-primary-600 hover:text-neutral-100'
					: '-left-1 bg-neutral-700/80 text-neutral-400 hover:bg-neutral-600 hover:text-neutral-200'}"
				onclick={handleCopy}
				aria-label="Copy message"
			>
				{#if copySuccess}
					<Check class="text-success-500" size={14} />
				{:else}
					<Copy size={14} />
				{/if}
			</button>
		{/if}
	</div>

	<div class="chat-meta">
		<time>
			{message.timestamp.toLocaleTimeString([], {
				hour: '2-digit',
				minute: '2-digit',
			})}
		</time>
		{#if !isUser && message.tokenUsage}
			<span>{message.tokenUsage.total} tokens</span>
		{/if}
	</div>
</div>

<style>
	@reference "../../app.css";

	/* Component-specific styles only.
	 * Markdown content styles are now global in app.css
	 * for reuse across the application.
	 */

	/* Typing indicator animation */
	.typing-dot {
		@apply h-1.5 w-1.5 animate-typing-dot rounded-full bg-primary-500;
	}

	/* Note: animation delay classes now use global utilities: animation-delay-160, animation-delay-320 */

	/* Tool execution spinner */
	.tool-spinner {
		@apply inline-block h-2.5 w-2.5 animate-spin rounded-full border-[1.5px] border-primary-500 border-t-transparent;
	}

	/* Streaming glow animation */
	.streaming-glow {
		@apply animate-stream-glow border-primary-500;
	}

	/* Tool accordion */
	.tool-accordion summary::-webkit-details-marker {
		display: none;
	}

	.tool-accordion summary {
		list-style: none;
	}

	/* Approval badge pulse animation - uses the shared animation from app.css */
	.approval-badge {
		@apply animate-approval-pulse;
	}
</style>
