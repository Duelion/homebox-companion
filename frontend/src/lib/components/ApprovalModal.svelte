<script lang="ts">
	/**
	 * ApprovalModal - Modal for batch approval of pending actions
	 *
	 * Displays all pending approvals in a clean, scannable list with
	 * individual and bulk approve/reject actions.
	 * Supports expanding items to view details or edit parameters.
	 */
	import { SvelteMap, SvelteSet } from 'svelte/reactivity';
	import TriangleAlert from '@lucide/svelte/icons/triangle-alert';
	import X from '@lucide/svelte/icons/x';
	import type { PendingApproval } from '../api/chat';
	import { chatStore } from '../stores/chat.svelte';
	import { showToast } from '../stores/ui.svelte';
	import Button from './Button.svelte';
	import ApprovalItemPanel from './ApprovalItemPanel.svelte';
	import { modalDialog } from '#lib/actions/dialog';

	interface Props {
		open: boolean;
		approvals: PendingApproval[];
		onclose?: () => void;
	}

	let { open = $bindable(), approvals, onclose }: Props = $props();

	const errors = new SvelteMap<string, string>();
	let processingIds = new SvelteSet<string>();
	let now = $state(Date.now());

	// Accordion state: track which approval is currently expanded (null = all collapsed)
	let expandedApprovalId = $state<string | null>(null);

	// Handler for when a panel wants to toggle its expanded state
	function handleToggleExpand(approvalId: string) {
		if (expandedApprovalId === approvalId) {
			// Collapse if already expanded
			expandedApprovalId = null;
		} else {
			// Expand this one, which implicitly collapses any other
			expandedApprovalId = approvalId;
		}
	}

	// Store user modifications for each approval (used by Approve All)
	let userModifications = new SvelteMap<string, Record<string, unknown> | undefined>();

	const invalidDrafts = new SvelteSet<string>();
	const hasInvalidDraft = $derived(approvals.some((a) => invalidDrafts.has(a.id)));

	// Handler for when a panel's modified params change
	function handleParamsChange(
		approvalId: string,
		modifiedParams: Record<string, unknown> | undefined,
		valid: boolean
	) {
		if (valid) invalidDrafts.delete(approvalId);
		else invalidDrafts.add(approvalId);
		if (modifiedParams) {
			userModifications.set(approvalId, modifiedParams);
		} else {
			userModifications.delete(approvalId);
		}
	}

	// Keep keyed editors alive while the dialog is closed. Never reuse a resolved proposal's edits.
	$effect(() => {
		const pending = new Set(approvals.map((a) => a.id));
		for (const id of userModifications.keys()) if (!pending.has(id)) userModifications.delete(id);
		for (const id of errors.keys()) if (!pending.has(id)) errors.delete(id);
		for (const id of invalidDrafts) if (!pending.has(id)) invalidDrafts.delete(id);
	});

	// Live countdown timer
	$effect(() => {
		if (!open || approvals.length === 0) return;

		now = Date.now();
		const interval = setInterval(() => {
			now = Date.now();
		}, 1000);

		return () => clearInterval(interval);
	});

	function handleClose() {
		open = false;
		onclose?.();
	}

	function handleBackdropClick(e: MouseEvent) {
		if (e.target === e.currentTarget) {
			handleClose();
		}
	}

	function handleCancel(event: Event) {
		event.preventDefault();
		handleClose();
	}

	// Get earliest expiry time for header countdown
	const earliestExpiry = $derived.by(() => {
		const validExpiries = approvals
			.filter((a) => a.expires_at && !processingIds.has(a.id))
			.map((a) => new Date(a.expires_at!).getTime());
		if (validExpiries.length === 0) return null;
		return Math.min(...validExpiries);
	});

	const countdownSeconds = $derived.by(() => {
		if (!earliestExpiry) return null;
		return Math.max(0, Math.ceil((earliestExpiry - now) / 1000));
	});

	function addProcessingId(id: string) {
		processingIds.add(id);
	}

	function removeProcessingId(id: string) {
		processingIds.delete(id);
	}

	async function handleApprove(approvalId: string, modifiedParams?: Record<string, unknown>) {
		addProcessingId(approvalId);
		// Collapse the item when approved
		if (expandedApprovalId === approvalId) {
			expandedApprovalId = null;
		}
		try {
			errors.delete(approvalId);
			await chatStore.approveAction(approvalId, modifiedParams);
		} catch (error) {
			errors.set(approvalId, error instanceof Error ? error.message : 'Review this action.');
			expandedApprovalId = approvalId;
		} finally {
			removeProcessingId(approvalId);
		}
	}

	async function handleReject(approvalId: string) {
		addProcessingId(approvalId);
		try {
			await chatStore.rejectAction(approvalId);
		} finally {
			removeProcessingId(approvalId);
		}
	}

	async function handleApproveAll() {
		// Approve all items, using any user modifications that have been made.
		// Capture IDs upfront since approvals array mutates as items are processed.
		const ids = approvals.map((a) => a.id);
		ids.forEach((id) => processingIds.add(id));

		// Collapse any expanded panel when approving all
		expandedApprovalId = null;

		// Process each item individually to handle partial failures gracefully
		for (const id of ids) {
			try {
				// Use stored user modifications if available
				const modifiedParams = userModifications.get(id);
				errors.delete(id);
				await chatStore.approveAction(id, modifiedParams);
			} catch (error) {
				errors.set(id, error instanceof Error ? error.message : 'Review this action.');
				expandedApprovalId ??= id;
			} finally {
				processingIds.delete(id);
			}
		}
	}

	async function handleRejectAll() {
		// Capture IDs upfront since approvals array mutates as items are processed.
		const ids = approvals.map((a) => a.id);
		ids.forEach((id) => processingIds.add(id));

		// Process each item individually to handle partial failures gracefully
		for (const id of ids) {
			try {
				await chatStore.rejectAction(id);
			} catch {
				// Error is already captured in chatStore.error - continue with remaining items
			} finally {
				processingIds.delete(id);
			}
		}
	}

	const isProcessingAny = $derived(processingIds.size > 0);

	// Check if any approvals remain - close modal with small delay for visual feedback
	$effect(() => {
		if (open && approvals.length === 0 && !isProcessingAny) {
			const timeout = setTimeout(() => {
				handleClose();
			}, 300);
			return () => clearTimeout(timeout);
		}
	});

	// Only expire idle cards whose own deadline has passed.
	$effect(() => {
		if (open && countdownSeconds === 0 && approvals.length > 0) {
			showToast('Pending actions have expired', 'warning');
			chatStore.clearExpiredApprovals(now, processingIds);
		}
	});
</script>

{#if approvals.length > 0}
	<dialog
		{@attach (dialog) => (open ? modalDialog(dialog).destroy : undefined)}
		aria-label="Actions Require Approval"
		class="fixed inset-0 z-50 m-0 {open
			? 'flex'
			: 'hidden'} size-full max-h-none max-w-none animate-fade-in items-center justify-center bg-neutral-950/70 p-4 backdrop-blur-sm backdrop:bg-transparent"
		onclick={handleBackdropClick}
		oncancel={handleCancel}
	>
		<div
			class="flex max-h-full w-full max-w-md animate-scale-in flex-col overflow-hidden rounded-2xl border border-warning-500/30 bg-neutral-900 shadow-xl"
		>
			<!-- Header -->
			<div
				class="flex items-center gap-3 border-b border-warning-500/20 bg-warning-500/10 px-5 py-4"
			>
				<div class="flex size-10 items-center justify-center rounded-xl bg-warning-500/20">
					<TriangleAlert class="text-warning-500" size={20} />
				</div>
				<div class="flex-1">
					<h3 class="text-h4 text-neutral-100">
						{approvals.length}
						{approvals.length === 1 ? 'Action Requires' : 'Actions Require'} Approval
					</h3>
					{#if countdownSeconds !== null}
						<p class="text-body-sm text-warning-500/80">
							Expires in {countdownSeconds}s
						</p>
					{/if}
				</div>
				<button type="button" class="btn-icon-touch" onclick={handleClose} aria-label="Close">
					<X size={20} />
				</button>
			</div>

			<!-- Approval List -->
			<div class="max-h-96 divide-y divide-neutral-800 overflow-y-auto">
				{#each approvals as approval (approval.id)}
					{#if errors.has(approval.id)}
						<p role="alert" class="px-4 py-2 text-body-sm text-error-300">
							{errors.get(approval.id)}
						</p>
					{/if}
					<ApprovalItemPanel
						{approval}
						isProcessing={processingIds.has(approval.id)}
						onApprove={handleApprove}
						onReject={handleReject}
						expanded={expandedApprovalId === approval.id}
						onToggleExpand={() => handleToggleExpand(approval.id)}
						onParamsChange={handleParamsChange}
					/>
				{/each}
			</div>

			<!-- Footer with Bulk Actions -->
			<div class="flex gap-3 border-t border-neutral-800 bg-neutral-950/50 px-5 py-4">
				<Button
					variant="secondary"
					size="md"
					full
					disabled={isProcessingAny}
					loading={isProcessingAny}
					onclick={handleRejectAll}
				>
					Reject All
				</Button>
				<Button
					variant="warning"
					size="md"
					full
					disabled={isProcessingAny || hasInvalidDraft}
					loading={isProcessingAny}
					onclick={handleApproveAll}
				>
					Approve All
				</Button>
			</div>
		</div>
	</dialog>
{/if}
