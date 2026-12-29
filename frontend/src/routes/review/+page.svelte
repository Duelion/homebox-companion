<script lang="ts">
	import { reprice } from '#lib/utils/purchasePrice';
	import { fromAction } from 'svelte/attachments';
	import { onNavigate, goto } from '$app/navigation';
	import { resolve } from '$app/paths';
	import { onMount, onDestroy, untrack } from 'svelte';
	import { ReviewEditor, copyReviewItem } from '#lib/services/reviewEditor.svelte';
	import { getConfig } from '#lib/api/settings';
	import { showToast } from '#lib/stores/ui.svelte';
	import { scanWorkflow } from '#lib/workflows/scan.svelte';
	import { prepareReviewItem } from '#lib/workflows/prepare-review-item';
	import { createObjectUrlManager } from '#lib/utils/objectUrl';
	import { routeGuards } from '#lib/utils/routeGuard';
	import { getInitPromise } from '#lib/services/bootstrap';
	import type { DeepReadonly, ReviewItem } from '#lib/types';
	import Button from '#lib/components/Button.svelte';
	import StepIndicator from '#lib/components/StepIndicator.svelte';
	import ThumbnailEditor from '#lib/components/ThumbnailEditor.svelte';
	import {
		ItemCoreFields,
		ItemExtendedFields,
		ItemCustomFields,
		TagSelector,
		AssetIdInput,
	} from '#lib/components/form';
	import AppContainer from '#lib/components/AppContainer.svelte';
	import ImagesPanel from '#lib/components/ImagesPanel.svelte';
	import AiCorrectionPanel from '#lib/components/AiCorrectionPanel.svelte';
	import BackLink from '#lib/components/BackLink.svelte';
	import ConfirmDialog from '#lib/components/ConfirmDialog.svelte';
	import DuplicateWarningIcon from '#lib/components/DuplicateWarningIcon.svelte';
	import InfoTooltip from '#lib/components/InfoTooltip.svelte';
	import { workflowLogger as log } from '#lib/utils/logger';
	import { longpress } from '#lib/actions/longpress';
	import SquarePen from '@lucide/svelte/icons/square-pen';
	import ImageIcon from '@lucide/svelte/icons/image';
	import ChevronsRight from '@lucide/svelte/icons/chevrons-right';
	import Check from '@lucide/svelte/icons/check';

	// Capture limits (loaded from config, with safe defaults)
	let maxImages = $state(30);
	let maxFileSizeMb = $state(10);

	// Get workflow reference
	const workflow = scanWorkflow;

	onNavigate(({ to }) => {
		if (!to || to.url.pathname === resolve('/review')) return;
		if (workflow.isEditingFailedItem) return workflow.cancelFailedItemEdit();
		// Confirmation already awaits its checkpoint. Only flush outstanding review edits.
		if (workflow.saveState !== 'saved') return workflow.persistAsync();
	});

	// Consume errors where they occur so navigation cannot surface a stale validation failure.
	$effect(() => {
		if (workflow.state.error) {
			showToast(workflow.state.error, 'error');
			workflow.clearError();
		}
	});

	// Object URL manager for cleanup
	const urlManager = createObjectUrlManager();

	// Derived state from workflow
	const detectedItems = $derived(workflow.state.detectedItems);
	const currentIndex = $derived(workflow.state.currentReviewIndex);
	const currentItem = $derived(workflow.currentItem);

	// Local UI state
	const editedItem = $derived(workflow.activeReviewDraft);
	let showExtendedFields = $state(false);
	let showCustomFields = $state(false);
	let showImagesPanel = $state(false);
	let showAiCorrection = $state(false);
	let showThumbnailEditor = $state(false);
	const editor = new ReviewEditor();
	let isAdvancing = $state(false);
	let importing = $state(false);
	const isProcessing = $derived(editor.isProcessing || isAdvancing || importing);
	const allImages = $derived([
		...(editedItem?.originalFile ? [editedItem.originalFile] : []),
		...(editedItem?.additionalImages ?? []),
	]);
	let showConfirmAllDialog = $state(false);

	// Track original images to detect modifications (for invalidating compressed URLs)
	let originalImages: readonly File[] = [];

	// Check if item has any extended field data
	function hasExtendedFieldData(item: DeepReadonly<ReviewItem> | null): boolean {
		if (!item) return false;
		return !!(
			item.manufacturer ||
			item.model_number ||
			item.serial_number ||
			item.purchase_price ||
			item.purchase_from ||
			item.notes
		);
	}

	// Check if item has any custom field data
	function hasCustomFieldData(item: DeepReadonly<ReviewItem> | null): boolean {
		if (!item?.custom_fields) return false;
		return Object.keys(item.custom_fields).length > 0;
	}

	// Identity defines the editor reset boundary, never each autosaved field update.
	$effect(() => {
		const identity = currentItem?.reviewId;
		void identity;
		untrack(() => {
			editor.invalidate();
			if (currentItem) {
				workflow.beginReviewDraft();
				// Build unified images array: original first, then additional
				const imageArray = [
					...(editedItem?.originalFile ? [editedItem.originalFile] : []),
					...(editedItem?.additionalImages || []),
				];
				originalImages = [...imageArray];
				showExtendedFields = hasExtendedFieldData(editedItem);
				showCustomFields = hasCustomFieldData(editedItem);
				showImagesPanel = false;
				showAiCorrection = false;
			}
		});
	});

	// Accordion behavior: when one panel opens, close the others
	function toggleExtendedFields() {
		showExtendedFields = !showExtendedFields;
		if (showExtendedFields) {
			showCustomFields = false;
			showImagesPanel = false;
			showAiCorrection = false;
		}
	}

	function toggleCustomFields() {
		showCustomFields = !showCustomFields;
		if (showCustomFields) {
			showExtendedFields = false;
			showImagesPanel = false;
			showAiCorrection = false;
		}
	}

	function toggleImagesPanel() {
		showImagesPanel = !showImagesPanel;
		if (showImagesPanel) {
			showExtendedFields = false;
			showCustomFields = false;
			showAiCorrection = false;
		}
	}

	function toggleAiCorrection() {
		showAiCorrection = !showAiCorrection;
		if (showAiCorrection) {
			showExtendedFields = false;
			showCustomFields = false;
			showImagesPanel = false;
		}
	}

	// Apply route guard
	onMount(async () => {
		// Wait for auth initialization to complete to avoid race conditions
		// where we check isAuthenticated before initializeAuth clears expired tokens
		await getInitPromise();

		if (!routeGuards.review()) return;

		// Load capture limits from config
		try {
			const config = await getConfig();
			maxImages = config.capture_max_images;
			maxFileSizeMb = config.capture_max_file_size_mb;
		} catch (error) {
			log.warn('Failed to load capture config, using defaults', error);
		}
	});

	// Cleanup on component unmount
	onDestroy(() => {
		editor.invalidate();
		urlManager.cleanup();
	});

	async function goBack() {
		if (workflow.isEditingFailedItem) {
			await workflow.cancelFailedItemEdit();
			goto(resolve('/summary'));
			return;
		}
		await workflow.backToCapture();
		goto(resolve('/capture'));
	}

	async function skipItem() {
		if (isAdvancing) return;
		isAdvancing = true;
		try {
			await workflow.skipItem();
			if (workflow.state.status === 'confirming') await goto(resolve('/summary'));
			else if (workflow.state.status === 'capturing') await goto(resolve('/capture'));

			// Scroll to top for next item
			window.scrollTo({ top: 0, behavior: 'smooth' });
		} finally {
			isAdvancing = false;
		}
	}

	async function confirmItem() {
		if (!editedItem || isAdvancing) return;
		isAdvancing = true;
		try {
			const item = copyReviewItem(editedItem);

			await workflow.confirmItem(item);
			if (workflow.state.status === 'confirming') await goto(resolve('/summary'));

			// Scroll to top for next item
			window.scrollTo({ top: 0, behavior: 'smooth' });
		} finally {
			isAdvancing = false;
		}
	}

	function handleLongPressConfirm() {
		if (workflow.isEditingFailedItem) return;
		showConfirmAllDialog = true;
	}

	async function handleConfirmAll() {
		// Prepare the current item with any user edits
		const preparedItem = editedItem ? copyReviewItem(editedItem) : undefined;

		// Use the workflow method that handles confirming all items including the current one
		await workflow.confirmAllRemainingItems(preparedItem);
		showConfirmAllDialog = false;

		// Validation can leave the workflow in review.
		if (workflow.state.status === 'confirming') goto(resolve('/summary'));
	}

	// Calculate remaining items count for dialog
	const remainingCount = $derived(detectedItems.length - currentIndex);

	function toggleTag(tagId: string) {
		if (!editedItem) return;

		const currentTags = editedItem.tag_ids || [];
		if (currentTags.includes(tagId)) {
			workflow.updateReviewDraft({ tag_ids: currentTags.filter((id) => id !== tagId) });
		} else {
			workflow.updateReviewDraft({ tag_ids: [...currentTags, tagId] });
		}
	}

	/** Handle asset ID changes */
	function handleAssetIdChange(value: string | null) {
		if (!editedItem) return;
		workflow.updateReviewDraft({ asset_id: value });
	}

	async function handleAiCorrection(correctionPrompt: string) {
		if (!editedItem) return;
		const reviewedItemId = currentItem?.reviewId;
		const sources = [...allImages];
		const corrected = await editor.correct(
			editedItem,
			editedItem.originalFile,
			correctionPrompt,
			() =>
				workflow.currentItem?.reviewId === reviewedItemId &&
				sources.length === allImages.length &&
				sources.every((file, i) => allImages[i] === file),
			(updates, siblings) => {
				if (workflow.isEditingFailedItem && siblings.length)
					throw new Error(
						'A failed submission can only be corrected to one item. Please request a single item.'
					);
				workflow.applyCorrection(updates, siblings, reviewedItemId);
			},
			() => editedItem?.tag_ids
		);
		if (corrected) showAiCorrection = false;
	}

	function setReviewImages(images: File[]) {
		if (editedItem)
			workflow.updateReviewDraft(
				prepareReviewItem(copyReviewItem(editedItem), images, originalImages)
			);
	}

	// Derived images with data URLs for thumbnail editor
	const availableImages = $derived(
		allImages.map((file) => ({
			file,
			dataUrl: urlManager.getUrl(file),
		}))
	);

	// Open thumbnail editor
	function openThumbnailEditor() {
		if (!editedItem) return;
		showThumbnailEditor = true;
	}

	// Handle thumbnail save from editor
	function handleThumbnailSave(
		dataUrl: string,
		sourceImageIndex: number,
		transform: import('#lib/types').ThumbnailTransform
	) {
		if (!editedItem) return;

		workflow.updateReviewDraft({ customThumbnail: dataUrl, thumbnailTransform: transform });

		// If thumbnail was created from a non-primary image, reorder so it becomes primary
		if (sourceImageIndex > 0 && sourceImageIndex < allImages.length) {
			const selectedImage = allImages[sourceImageIndex];
			const reorderedImages = [
				selectedImage,
				...allImages.slice(0, sourceImageIndex),
				...allImages.slice(sourceImageIndex + 1),
			];
			setReviewImages(reorderedImages);
			// Update transform's sourceImageIndex since we reordered
			workflow.updateReviewDraft({ thumbnailTransform: { ...transform, sourceImageIndex: 0 } });
		}

		showThumbnailEditor = false;
	}

	// Derived display thumbnail - custom takes precedence, then first image
	const displayThumbnail = $derived.by(() => {
		if (!editedItem) return null;
		if (editedItem.customThumbnail) return editedItem.customThumbnail;
		if (allImages.length > 0) return urlManager.getUrl(allImages[0]);
		return null;
	});

	// Sync object URLs when images change (cleanup removed files only)
	$effect(() => {
		urlManager.sync(allImages);
	});
</script>

<svelte:head>
	<title>Review Items - Homebox Companion</title>
</svelte:head>

<div class="animate-in pb-32">
	<StepIndicator currentStep={3} />

	<h2 class="mb-1 text-h2 text-neutral-100">Review Items</h2>
	<p class="mb-6 text-body-sm text-neutral-400">Edit or skip detected items</p>
	{#if !workflow.isEditingFailedItem}
		<p class="mb-4 text-caption text-neutral-400" role="status" aria-live="polite">
			{workflow.saveState === 'saving'
				? 'Saving draft…'
				: workflow.saveState === 'saved'
					? 'Draft saved'
					: 'Unable to save. Keep this page open and retry.'}
		</p>
		{#if workflow.saveState === 'error'}
			<Button variant="secondary" onclick={() => workflow.persistAsync()}>Retry save</Button>
		{/if}
	{/if}

	<BackLink
		href={workflow.isEditingFailedItem ? '/summary' : '/capture'}
		label={workflow.isEditingFailedItem ? 'Back to Summary' : 'Back to Capture'}
		onclick={goBack}
		disabled={isProcessing}
	/>

	{#if editedItem}
		{const thumbnail = $derived(displayThumbnail)}

		<div
			class="mb-4 overflow-hidden rounded-2xl border border-neutral-700 bg-neutral-900 shadow-md"
		>
			<!-- Thumbnail section -->
			{#if thumbnail}
				<div class="group relative aspect-video bg-neutral-800">
					<img src={thumbnail} alt={editedItem.name} class="size-full object-contain" />
					<!-- Edit overlay - always visible on mobile, hover on desktop -->
					<button
						type="button"
						class="absolute right-3 bottom-3 flex min-h-touch items-center gap-2 rounded-lg bg-neutral-950/70 px-3 py-2.5 text-body-sm text-neutral-100 transition-all hover:bg-neutral-950/90 focus:ring-2 focus:ring-neutral-100/50 focus:outline-hidden focus-visible:opacity-100 md:group-hover:opacity-100 md:[@media(hover:hover)]:opacity-0"
						onclick={openThumbnailEditor}
						aria-label="Edit thumbnail image"
					>
						<SquarePen size={16} strokeWidth={1.5} />
						<span>Edit Thumbnail</span>
					</button>
					{#if editedItem.customThumbnail}
						<span
							class="absolute top-3 left-3 rounded bg-primary-600/90 px-2 py-1 text-caption font-medium text-neutral-100"
						>
							Custom
						</span>
					{/if}
				</div>
			{:else}
				<!-- No image placeholder -->
				<div
					class="flex aspect-video flex-col items-center justify-center bg-neutral-800 text-neutral-500"
				>
					<ImageIcon class="mb-2 opacity-40" size={64} strokeWidth={1} />
					<p class="text-body-sm">No image available</p>
					<p class="mt-1 text-caption">Add photos below</p>
				</div>
			{/if}

			<!-- Duplicate warning banner -->
			{#if editedItem.duplicate_match}
				<div
					class="mx-4 mt-4 flex items-center gap-3 rounded-lg border border-warning-500/30 bg-warning-500/10 p-3"
				>
					<DuplicateWarningIcon match={editedItem.duplicate_match} />
					<div class="text-body-sm">
						<p class="font-medium text-warning-300">Possible Duplicate</p>
						<p class="text-warning-200/80">This item may already exist in your inventory</p>
						<p class="mt-0.5 text-caption text-warning-200/60">
							Serial number "{editedItem.duplicate_match.serial_number}" found in "{editedItem
								.duplicate_match.item_name}"
						</p>
					</div>
				</div>
			{/if}

			<div class="space-y-5 p-4">
				<!-- Core fields: name, quantity, description -->
				<ItemCoreFields
					bind:name={() => editedItem!.name, (name) => workflow.updateReviewDraft({ name })}
					bind:quantity={
						() => editedItem!.quantity,
						(quantity) =>
							workflow.updateReviewDraft({
								quantity,
								purchase_price: reprice(editedItem!.purchase_price, editedItem!.quantity, quantity),
							})
					}
					bind:description={
						() => editedItem!.description,
						(description) => workflow.updateReviewDraft({ description })
					}
					idPrefix="review"
				/>

				<!-- Asset ID field -->
				<AssetIdInput
					identity={currentItem}
					value={editedItem.asset_id ?? null}
					onChange={handleAssetIdChange}
				/>

				<!-- Tags with chip selection -->
				<TagSelector selectedIds={[...(editedItem.tag_ids ?? [])]} onToggle={toggleTag} />

				<!-- Extended fields panel -->
				{#key currentItem?.reviewId}
					<ItemExtendedFields
						quantity={editedItem.quantity}
						bind:manufacturer={
							() => editedItem!.manufacturer,
							(manufacturer) => workflow.updateReviewDraft({ manufacturer })
						}
						bind:modelNumber={
							() => editedItem!.model_number,
							(model_number) => workflow.updateReviewDraft({ model_number })
						}
						bind:serialNumber={
							() => editedItem!.serial_number,
							(serial_number) => workflow.updateReviewDraft({ serial_number })
						}
						bind:purchasePrice={
							() => editedItem!.purchase_price,
							(purchase_price) => workflow.updateReviewDraft({ purchase_price })
						}
						bind:purchaseFrom={
							() => editedItem!.purchase_from,
							(purchase_from) => workflow.updateReviewDraft({ purchase_from })
						}
						bind:notes={() => editedItem!.notes, (notes) => workflow.updateReviewDraft({ notes })}
						expanded={showExtendedFields}
						onToggle={toggleExtendedFields}
						idPrefix="review"
					/>
				{/key}

				<!-- Custom fields panel (only when custom fields are configured) -->
				{#if editedItem.custom_fields && Object.keys(editedItem.custom_fields).length > 0}
					<ItemCustomFields
						bind:customFields={
							() => editedItem!.custom_fields!,
							(custom_fields) => workflow.updateReviewDraft({ custom_fields })
						}
						expanded={showCustomFields}
						onToggle={toggleCustomFields}
						idPrefix="review"
					/>
				{/if}

				<!-- Images panel -->
				{#key currentItem?.reviewId}
					<ImagesPanel
						bind:importing
						bind:images={() => allImages, setReviewImages}
						customThumbnail={editedItem.customThumbnail}
						onCustomThumbnailClear={() => {
							if (editedItem) {
								workflow.updateReviewDraft({ customThumbnail: undefined });
							}
						}}
						expanded={showImagesPanel}
						onToggle={toggleImagesPanel}
						{maxFileSizeMb}
						{maxImages}
					/>
				{/key}

				<!-- AI Correction panel -->
				<AiCorrectionPanel
					expanded={showAiCorrection}
					loading={editor.isProcessing}
					disabled={importing || isAdvancing}
					onToggle={toggleAiCorrection}
					onCorrect={handleAiCorrection}
				/>
			</div>
		</div>
	{:else}
		<div class="py-12 text-center text-neutral-500">
			<p>No items to review</p>
		</div>
	{/if}

	{#if showThumbnailEditor && editedItem && allImages.length > 0}
		<ThumbnailEditor
			images={availableImages}
			itemName={editedItem.name}
			initialTransform={editedItem.thumbnailTransform}
			onSave={handleThumbnailSave}
			onClose={() => (showThumbnailEditor = false)}
		/>
	{/if}
</div>

<!-- Sticky action footer -->
{#if editedItem}
	<div
		class="fixed inset-x-0 bottom-nav-offset z-40 border-t border-neutral-700 bg-neutral-900/95 backdrop-blur-lg"
	>
		<AppContainer>
			<!-- Item counter in footer for mobile - positioned above bottom nav -->
			<div class="flex items-center justify-center py-3 md:hidden">
				<span class="text-body-sm font-medium text-neutral-300">
					Item {currentIndex + 1} of {detectedItems.length}
				</span>
			</div>
			<!-- Action buttons -->
			<div class="flex gap-3 px-4 pb-4">
				{#if !workflow.isEditingFailedItem}
					<div class="flex-1">
						<Button variant="secondary" full onclick={skipItem} disabled={isProcessing}>
							<ChevronsRight size={20} strokeWidth={1.5} />
							<span>Skip</span>
						</Button>
					</div>
				{/if}
				<div
					class="flex flex-1 items-center gap-1"
					{@attach fromAction(longpress, () => ({
						onLongPress: handleLongPressConfirm,
						disabled: isProcessing || workflow.isEditingFailedItem,
					}))}
				>
					<Button variant="primary" full onclick={confirmItem} disabled={isProcessing}>
						<Check size={20} strokeWidth={2} />
						<span>{workflow.isEditingFailedItem ? 'Save Changes' : 'Confirm'}</span>
					</Button>
					{#if !workflow.isEditingFailedItem}
						<InfoTooltip text="Long-press to confirm all remaining items at once." />
					{/if}
				</div>
			</div>
		</AppContainer>
	</div>
{/if}

<!-- Confirm All Dialog -->
<ConfirmDialog
	open={showConfirmAllDialog}
	title="Confirm All Remaining Items"
	message="Confirm all {remainingCount} remaining {remainingCount === 1
		? 'item'
		: 'items'} and proceed to review & submit?"
	confirmLabel="Confirm All"
	cancelLabel="Cancel"
	onConfirm={handleConfirmAll}
	onCancel={() => (showConfirmAllDialog = false)}
/>
