<script lang="ts">
	import { goto } from '$app/navigation';
	import { resolve } from '$app/paths';
	import { onDestroy, onMount, untrack } from 'svelte';
	import { SvelteMap, SvelteSet } from 'svelte/reactivity';
	import { slide } from 'svelte/transition';
	import { prefersReducedMotion } from 'svelte/motion';
	import { resetLocationState } from '#lib/stores/locations.svelte';
	import { showToast } from '#lib/stores/ui.svelte';
	import { markSessionExpired } from '#lib/stores/auth.svelte';
	import { scanWorkflow } from '#lib/workflows/scan.svelte';
	import { hasToken } from '#lib/utils/token';
	import { routeGuards } from '#lib/utils/routeGuard';
	import { getInitPromise } from '#lib/services/bootstrap';
	import { createLogger } from '#lib/utils/logger';
	import { getConfig } from '#lib/api/settings';
	import { validateCaptureImage } from '#lib/utils/validateCaptureImage';
	import { captureSessionScope } from '#lib/services/scanPersistence';
	import { shouldUseInPageCamera } from '#lib/utils/cameraCapture';
	import CameraCapture from '#lib/components/CameraCapture.svelte';
	import Button from '#lib/components/Button.svelte';
	import AppContainer from '#lib/components/AppContainer.svelte';
	import StepIndicator from '#lib/components/StepIndicator.svelte';
	import AnalysisProgressBar from '#lib/components/AnalysisProgressBar.svelte';
	import StatusIcon from '#lib/components/StatusIcon.svelte';
	import { AssetIdInput } from '#lib/components/form';
	import InfoTooltip from '#lib/components/InfoTooltip.svelte';
	import TriangleAlert from '@lucide/svelte/icons/triangle-alert';
	import RefreshCw from '@lucide/svelte/icons/refresh-cw';
	import ChevronRight from '@lucide/svelte/icons/chevron-right';
	import ChevronLeft from '@lucide/svelte/icons/chevron-left';
	import Trash2 from '@lucide/svelte/icons/trash-2';
	import ChevronDown from '@lucide/svelte/icons/chevron-down';
	import X from '@lucide/svelte/icons/x';
	import Camera from '@lucide/svelte/icons/camera';
	import Plus from '@lucide/svelte/icons/plus';
	import { tick } from 'svelte';
	import { createUuidV4 } from '#lib/utils/uuid';
	import Upload from '@lucide/svelte/icons/upload';
	import Image from '@lucide/svelte/icons/image';
	import MapPin from '@lucide/svelte/icons/map-pin';

	const log = createLogger({ prefix: 'Capture' });

	// Capture limits (loaded from config, with safe defaults)
	let maxImages = $state(30);
	let maxFileSizeMb = $state(10);

	const workflow = scanWorkflow;
	let emptyId = $state<string | null>(
		untrack(() => (workflow.state.images.length ? null : createUuidV4()))
	);
	let emptyCard = $state<HTMLDivElement>();
	async function addItem() {
		emptyId ??= createUuidV4();
		await tick();
		if (!disposed) emptyCard?.focus();
	}
	// Each card imports in selection order. Invalidating a card also detaches
	// any browser decode that cannot itself be aborted.
	const imports = new SvelteMap<string, { controller: AbortController; tail: Promise<unknown> }>();

	function cancelImports(id?: string | null) {
		for (const [key, batch] of imports) {
			if (id && key !== id) continue;
			batch.controller.abort();
			imports.delete(key);
		}
	}
	let pickerTarget: string | null = null;
	let fileInput = $state<HTMLInputElement>();
	let cameraInput = $state<HTMLInputElement>();

	// Local UI state (not workflow state)
	let expandedImages = new SvelteSet<number>();
	let additionalImageInputs: { [key: number]: HTMLInputElement } = {};
	let additionalCameraInputs: { [key: number]: HTMLInputElement } = {};
	let analysisAnimationComplete = $state(false);
	let isStartingAnalysis = $state(false);
	let scrollTimeout: number | null = null;
	let disposed = false;

	function clearScrollTimeout(): void {
		if (scrollTimeout !== null) {
			window.clearTimeout(scrollTimeout);
			scrollTimeout = null;
		}
	}

	// Track object URLs for cleanup (prevents memory leaks)
	// Note: We only revoke URLs when images are explicitly removed, NOT on component
	// destroy. This is because the workflow state persists across navigation, and
	// we need the URLs to remain valid if the user navigates back to this page.
	// The browser automatically cleans up Object URLs when the page/tab is closed.
	// eslint-disable-next-line svelte/prefer-svelte-reactivity -- Internal tracking, not reactive state
	const createdObjectUrls = new Set<string>();

	/** Create an object URL and track it for cleanup */
	function createTrackedObjectUrl(file: File): string {
		const url = URL.createObjectURL(file);
		createdObjectUrls.add(url);
		return url;
	}

	/** Revoke an object URL and remove from tracking */
	function revokeObjectUrl(url: string): void {
		// Only revoke if we created this URL (it's in our tracking set)
		// This handles the case where user navigates back and URLs were
		// created in a previous component instance
		if (createdObjectUrls.has(url)) {
			URL.revokeObjectURL(url);
			createdObjectUrls.delete(url);
			log.debug(`Revoked object URL (${createdObjectUrls.size} remaining)`);
		} else {
			// URL was created by a previous component instance - still try to revoke
			// to free memory, but don't log errors since this is expected behavior
			try {
				URL.revokeObjectURL(url);
			} catch {
				// Ignore - URL may have already been revoked or is invalid
			}
		}
	}

	// Get workflow state for reading

	// A history visit keeps the review checkpoint; restarting capture is an explicit review action.
	let reviewPreview = $state(untrack(() => workflow.state.status === 'reviewing'));

	// Derived values from workflow state
	// Using getter pattern to ensure reactivity with class-based $state
	let images = $derived(workflow.state.images);
	let status = $derived(workflow.state.status);
	let isAnalyzing = $derived(status === 'analyzing');
	let progress = $derived(workflow.state.analysisProgress);
	let imageStatuses = $derived(workflow.state.imageStatuses);
	let locationPath = $derived(workflow.state.locationPath);
	let parentItemName = $derived(workflow.state.parentItemName);

	// Analysis status counts (computed once for efficiency)
	let failedImageCount = $derived(
		Object.values(imageStatuses).filter((s) => s === 'failed').length
	);
	let succeededImageCount = $derived(
		Object.values(imageStatuses).filter((s) => s === 'success').length
	);
	let detectedItemCount = $derived(workflow.state.detectedItems.length);

	// Total image count including additional images (for limit enforcement)
	let totalImageCount = $derived(
		images.reduce((count, img) => count + 1 + (img.additionalFiles?.length || 0), 0)
	);

	// True while analyzing OR while the completion animation is playing
	// This prevents UI elements from appearing/disappearing during animation
	let showAnalyzingUI = $derived(
		!reviewPreview && (isAnalyzing || (status === 'reviewing' && !analysisAnimationComplete))
	);

	// Cleanup orphaned Object URLs when workflow is reset (images array becomes empty)
	// This handles cases like workflow.startNew() or workflow.reset()
	let previousImageCount = 0;
	$effect(() => {
		const currentCount = images.length;
		// If images were cleared (went to 0 from non-zero), revoke all tracked URLs
		if (previousImageCount > 0 && currentCount === 0) {
			log.debug(`Workflow reset detected, revoking ${createdObjectUrls.size} orphaned URLs`);
			for (const url of createdObjectUrls) {
				URL.revokeObjectURL(url);
			}
			createdObjectUrls.clear();
		}
		previousImageCount = currentCount;
	});

	// Apply route guard; an existing review is shown as a read-only source-photo preview.
	onMount(async () => {
		// Wait for auth initialization to complete to avoid race conditions
		// where we check isAuthenticated before initializeAuth clears expired tokens
		await getInitPromise();

		if (disposed || !routeGuards.capture()) return;
		reviewPreview = workflow.state.status === 'reviewing';

		// Load capture limits from config
		try {
			const config = await getConfig();
			if (disposed) return;
			maxImages = config.capture_max_images;
			maxFileSizeMb = config.capture_max_file_size_mb;
		} catch (error) {
			log.warn('Failed to load capture config, using defaults', error);
		}

		if (disposed) return;

		// If workflow is complete (just finished submission), reset for a new scan session
		if (workflow.state.status === 'complete') {
			log.info('Workflow complete, resetting for new scan session');
			workflow.startNew();
		}
	});

	// Watch for workflow errors
	$effect(() => {
		if (workflow.state.error) {
			showToast(workflow.state.error, 'error');
			workflow.clearError();
		}
	});

	onDestroy(() => {
		disposed = true;
		cancelImports();
		clearScrollTimeout();
	});

	// Handle analysis animation completion - navigate directly to avoid CaptureButtons appearing
	function handleAnalysisComplete(attemptId: number) {
		if (reviewPreview) return;
		if (workflow.analysisAttemptId !== attemptId || workflow.state.status !== 'reviewing') return;

		analysisAnimationComplete = true;
		// Clear progress after animation finishes
		workflow.clearAnalysisProgress(attemptId);

		// Navigate immediately to prevent UI shift from buttons reappearing
		if (workflow.analysisAttemptId === attemptId && workflow.state.status === 'reviewing') {
			goto(resolve('/review'));
		}
	}

	// ==========================================================================
	// FILE HANDLING
	// ==========================================================================

	type FileOptions = {
		cameraSignal?: AbortSignal;
		cardId?: string;
	};

	async function acceptFiles(files: File[], options: FileOptions) {
		const { cardId, cameraSignal } = options;
		if (!cardId || !files.length || cameraSignal?.aborted) return;
		const previous = imports.get(cardId);
		const controller = previous?.controller ?? new AbortController();
		const { signal } = controller;
		const scope = JSON.stringify(captureSessionScope());
		const locationId = workflow.state.locationId;
		const attemptId = workflow.analysisAttemptId;
		const isCurrent = () =>
			!disposed &&
			!signal.aborted &&
			!cameraSignal?.aborted &&
			scope !== 'null' &&
			JSON.stringify(captureSessionScope()) === scope &&
			workflow.state.locationId === locationId &&
			workflow.analysisAttemptId === attemptId &&
			['idle', 'capturing'].includes(workflow.state.status) &&
			(cardId === emptyId || workflow.state.images.some((image) => image.cardId === cardId));

		const run = async () => {
			if (!isCurrent()) return;
			let cancel!: () => void;
			const cancelled = new Promise<void>((resolve) => {
				cancel = () => resolve();
			});
			signal.addEventListener('abort', cancel, { once: true });
			cameraSignal?.addEventListener('abort', cancel, { once: true });
			try {
				return await Promise.race([
					processFiles(files, cardId, !!cameraSignal, isCurrent),
					cancelled,
				]);
			} finally {
				signal.removeEventListener('abort', cancel);
				cameraSignal?.removeEventListener('abort', cancel);
			}
		};
		const tail = previous ? previous.tail.then(run, run) : run();
		imports.set(cardId, { controller, tail });
		try {
			return (await tail) || undefined;
		} finally {
			if (imports.get(cardId)?.tail === tail) imports.delete(cardId);
		}
	}

	async function processFiles(
		files: File[],
		cardId: string,
		fromCamera: boolean,
		isCurrent: () => boolean
	): Promise<string | undefined> {
		let rejection: string | undefined;
		for (const file of files) {
			let validated: File;
			try {
				validated = await validateCaptureImage(file, maxFileSizeMb);
			} catch (error) {
				rejection = error instanceof Error ? error.message : 'Unable to read this image.';
				if (!isCurrent()) return;
				showToast(rejection, 'warning');
				continue;
			}
			if (!isCurrent()) return 'The scan has changed.';
			const current = workflow.state.images;
			const count = current.reduce(
				(total, image) => total + 1 + (image.additionalFiles?.length ?? 0),
				0
			);
			if (count >= maxImages) {
				rejection = `Maximum ${maxImages} images allowed`;
				showToast(rejection, 'warning');
				return rejection;
			}
			if (fromCamera) acceptedPhotos.set(file, validated);
			const previewUrl = createTrackedObjectUrl(validated);
			const currentIndex = current.findIndex((image) => image.cardId === cardId);
			if (currentIndex >= 0) {
				workflow.addAdditionalImages(currentIndex, [validated], [previewUrl]);
			} else {
				workflow.addImage({
					cardId,
					file: validated,
					dataUrl: previewUrl,
					separateItems: false,
					extraInstructions: '',
				});
				if (emptyId === cardId) emptyId = null;
				expandedImages.clear();
			}
		}
		return rejection;
	}

	function handleFileSelect(e: Event) {
		const input = e.target as HTMLInputElement;
		const files = Array.from(input.files ?? []);
		input.value = '';
		const id = input === fileInput ? (pickerTarget ?? emptyId) : emptyId;
		pickerTarget = null;
		if (id) void acceptFiles(files, { cardId: id });
	}

	function handleAdditionalImageSelect(imageIndex: number, e: Event) {
		const input = e.target as HTMLInputElement;
		const files = Array.from(input.files ?? []);
		input.value = '';
		const cardId = images[imageIndex]?.cardId;
		if (cardId) void acceptFiles(files, { cardId });
	}

	/** Keep ordinary text paste intact; validate clipboard photos through the same path. */
	function handlePaste(imageIndex: number, e: ClipboardEvent) {
		const files = Array.from(e.clipboardData?.items ?? [])
			.filter((item) => item.type.startsWith('image/'))
			.map((item) => item.getAsFile())
			.filter((file): file is File => file !== null);
		if (!files.length) return;
		e.preventDefault();
		const cardId = images[imageIndex]?.cardId;
		if (cardId) void acceptFiles(files, { cardId });
	}

	// ==========================================================================
	// CAMERA
	// ==========================================================================

	/**
	 * The photo list the open in-page camera adds to: the main list, or the additional photos of
	 * one image. Mobile browsers open their camera app from the capture inputs instead.
	 */
	let cameraTarget = $state<{ cardId: string } | null>(null);

	function openCamera(imageIndex?: number) {
		if (shouldUseInPageCamera()) {
			const cardId = imageIndex === undefined ? emptyId : images[imageIndex]?.cardId;
			if (!cardId) return;
			if (totalImageCount >= maxImages) showToast(`Maximum ${maxImages} images allowed`, 'warning');
			else cameraTarget = { cardId };
		} else if (imageIndex === undefined) {
			cameraInput?.click();
		} else {
			additionalCameraInputs[imageIndex]?.click();
		}
	}

	// Validation stores a normalized copy of each file. This lets a photo deleted in the camera view be
	// found in the workflow.
	const acceptedPhotos = new WeakMap<File, File>();

	function removeCameraPhoto(file: File) {
		const stored = acceptedPhotos.get(file);
		if (!stored) return;
		const index = images.findIndex((image) => image.file === stored);
		if (index !== -1) {
			if (images[index].additionalFiles?.length) {
				revokeObjectUrl(images[index].dataUrl);
				workflow.promoteNextPhoto(index);
			} else {
				const id = images[index].cardId;
				removeImage(index);
				emptyId = id ?? createUuidV4();
			}
			return;
		}
		for (const [imageIndex, image] of images.entries()) {
			const additionalIndex = image.additionalFiles?.indexOf(stored) ?? -1;
			if (additionalIndex !== -1) {
				removeAdditionalImage(imageIndex, additionalIndex);
				return;
			}
		}
	}

	function chooseFileInsteadOfCamera() {
		const id = cameraTarget?.cardId;
		cameraTarget = null;
		if (!id) return;
		pickerTarget = id;
		fileInput?.click();
	}

	// ==========================================================================
	// IMAGE ACTIONS
	// ==========================================================================

	function toggleImageExpanded(index: number) {
		if (expandedImages.has(index)) {
			// Collapse if already expanded
			expandedImages.clear();
		} else {
			// Expand this one and collapse all others
			expandedImages.clear();
			expandedImages.add(index);
		}
	}

	function removeImage(index: number) {
		// Revoke object URLs before removing to free memory
		const imageToRemove = images[index];
		if (imageToRemove) {
			if (imageToRemove.cardId) cancelImports(imageToRemove.cardId);
			revokeObjectUrl(imageToRemove.dataUrl);
			// Also revoke any additional image URLs
			if (imageToRemove.additionalDataUrls) {
				for (const url of imageToRemove.additionalDataUrls) {
					revokeObjectUrl(url);
				}
			}
		}

		workflow.removeImage(index);
		if (!workflow.state.images.length) emptyId ??= createUuidV4();
		// Update expanded indices: remove this index and shift higher indices down
		const updated = [...expandedImages]
			.filter((i) => i !== index)
			.map((i) => (i > index ? i - 1 : i));
		expandedImages.clear();
		updated.forEach((i) => expandedImages.add(i));
	}

	function updateImageOption(
		index: number,
		field: 'separateItems' | 'extraInstructions' | 'assetId',
		value: boolean | string | null
	) {
		workflow.updateImageOptions(index, { [field]: value });
	}

	function removeAdditionalImage(imageIndex: number, additionalIndex: number) {
		// Revoke object URL before removing to free memory
		const image = images[imageIndex];
		if (image?.additionalDataUrls?.[additionalIndex]) {
			revokeObjectUrl(image.additionalDataUrls[additionalIndex]);
		}

		workflow.removeAdditionalImage(imageIndex, additionalIndex);
	}

	// ==========================================================================
	// HELPERS
	// ==========================================================================

	function goBack() {
		resetLocationState();
		workflow.clearLocation();
		goto(resolve('/location'));
	}

	// ==========================================================================
	// ANALYSIS - delegate to workflow
	// ==========================================================================

	async function startAnalysis() {
		// Entry logging
		log.info('Analyze button clicked');

		// Prevent double-clicks
		if (imports.size > 0 || isStartingAnalysis || isAnalyzing) {
			log.debug('Analysis already starting or in progress, ignoring click');
			return;
		}

		isStartingAnalysis = true;
		log.debug('Starting analysis flow...');
		let startingAttemptId = workflow.analysisAttemptId;

		try {
			// Check token validity before starting analysis
			log.debug('Checking authentication...');
			if (!hasToken()) {
				// Token missing - trigger re-auth modal
				log.warn('Auth check failed, marking session expired');
				markSessionExpired();
				return;
			}
			log.debug('Auth check passed');

			// Before workflow call
			log.info(`Starting workflow analysis for ${workflow.state.images.length} image(s)`);
			analysisAnimationComplete = false;
			// Collapse all expanded cards when analysis starts
			expandedImages.clear();
			// Scroll to top of app after analysis starts
			clearScrollTimeout();
			scrollTimeout = window.setTimeout(() => {
				scrollTimeout = null;
				window.scrollTo({ top: 0, behavior: 'smooth' });
			}, 100);
			const analysisPromise = workflow.startAnalysis();
			startingAttemptId = workflow.analysisAttemptId;
			await analysisPromise;
			log.debug('Workflow.startAnalysis() completed');
		} catch (error) {
			// Error logging
			log.error('Analysis failed with exception', error);
			throw error;
		} finally {
			if (workflow.analysisAttemptId === startingAttemptId) {
				isStartingAnalysis = false;
			}
		}
	}

	function cancelAnalysis() {
		clearScrollTimeout();
		workflow.cancelAnalysis();
		// Reset the starting flag in case cancel happened during startup
		isStartingAnalysis = false;
	}
</script>

<svelte:head>
	<title>Capture Items - Homebox Companion</title>
</svelte:head>

<div class="animate-in pb-28">
	<StepIndicator currentStep={2} />

	{#if reviewPreview}
		<h2 class="mb-1 text-h2 text-neutral-100">Capture items</h2>
		<p class="mb-6 text-body-sm text-neutral-400">
			Your analyzed photos are shown below. Return to Review to continue with your saved edits.
		</p>
		{#if locationPath}
			<p class="mb-4 text-body-sm text-neutral-300">Location: {locationPath}</p>
		{/if}
		<div class="space-y-4">
			{#each images as image, index (image.dataUrl)}
				<div class="space-y-3 card">
					<h3 class="text-body-sm font-semibold text-neutral-200">Item photo {index + 1}</h3>
					<img
						src={image.dataUrl}
						alt="Captured {index + 1}"
						class="max-h-64 w-full rounded-lg object-contain"
					/>
					{#if image.additionalDataUrls?.length}
						<div class="flex flex-wrap gap-3">
							{#each image.additionalDataUrls as additionalUrl, additionalIndex (additionalUrl)}
								<img
									src={additionalUrl}
									alt="Item {index + 1}, additional photo {additionalIndex + 1}"
									class="size-20 rounded-lg object-contain"
								/>
							{/each}
						</div>
					{/if}
				</div>
			{/each}
		</div>
	{:else}
		<div class="mb-4 flex items-center gap-2 sm:gap-3">
			<button
				type="button"
				class="inline-flex min-h-touch min-w-touch shrink-0 items-center justify-center rounded-lg bg-primary-500/10 text-neutral-400 transition-colors hover:bg-primary-500/20 hover:text-neutral-200"
				aria-label="Change location"
				onclick={goBack}
				disabled={isAnalyzing || status === 'partial_analysis'}
			>
				<ChevronLeft size={24} strokeWidth={2} />
			</button>
			<div class="min-w-0 flex-1">
				<h2 class="text-h2 text-neutral-100 max-[370px]:text-h3">Capture items</h2>
				{#if locationPath}
					<div class="mt-1 flex items-center gap-1 text-body-sm text-neutral-400">
						<MapPin class="shrink-0" size={16} strokeWidth={1.5} />
						<span class="wrap-anywhere">{locationPath}</span>
					</div>
				{/if}
				{#if parentItemName}
					<p class="pl-5 text-body-sm wrap-anywhere text-neutral-400">
						Inside: <span class="font-semibold text-primary-400">{parentItemName}</span>
					</p>
				{/if}
			</div>
			{#if !showAnalyzingUI && status !== 'partial_analysis'}
				<span class="shrink-0 text-caption text-neutral-400">
					{totalImageCount} / {maxImages} photos
				</span>
			{/if}
		</div>

		<!-- Analysis progress bar (above images for context) -->
		{#if progress && showAnalyzingUI}
			<div class="mb-4">
				{#key workflow.analysisAttemptId}
					{const analysisAttemptId = $derived(workflow.analysisAttemptId)}
					<AnalysisProgressBar
						current={progress.current}
						total={progress.total}
						runId={analysisAttemptId}
						ready={status === 'reviewing'}
						message={status === 'reviewing'
							? 'Analysis complete!'
							: progress.message || 'Analyzing...'}
						onComplete={() => handleAnalysisComplete(analysisAttemptId)}
					/>
				{/key}
			</div>
		{/if}

		<!-- Partial failure panel (when some images failed analysis) -->
		{#if status === 'partial_analysis'}
			<div
				class="mb-4 rounded-xl border border-warning-500/30 bg-warning-500/10 p-4"
				transition:slide={{ duration: prefersReducedMotion.current ? 0 : 200 }}
			>
				<div class="mb-4 flex items-start gap-3">
					<!-- Warning icon -->
					<TriangleAlert class="mt-0.5 shrink-0 text-warning-400" size={24} strokeWidth={1.5} />

					<div class="flex-1">
						<h3 class="mb-1 text-body font-semibold text-warning-100">
							Some Images Failed to Analyze
						</h3>
						<p class="mb-3 text-body-sm text-warning-200/80">
							{failedImageCount} of {images.length} image(s) could not be processed. You can retry the
							failed images, continue with the successful ones, or remove the failed images.
						</p>

						<!-- Stats -->
						<div class="mb-4 flex gap-4 text-caption">
							<div class="flex items-center gap-1.5">
								<div class="size-2 rounded-full bg-success-400"></div>
								<span class="text-neutral-300">{succeededImageCount} succeeded</span>
							</div>
							<div class="flex items-center gap-1.5">
								<div class="size-2 rounded-full bg-error-400"></div>
								<span class="text-neutral-300">{failedImageCount} failed</span>
							</div>
							<div class="flex items-center gap-1.5">
								<div class="size-2 rounded-full bg-primary-400"></div>
								<span class="text-neutral-300">{detectedItemCount} items detected</span>
							</div>
						</div>

						<!-- Action buttons -->
						<div class="flex flex-col gap-2 sm:flex-row">
							<Button
								variant="warning"
								onclick={async () => {
									// Reset animation flag so progress bar works correctly
									analysisAnimationComplete = false;
									await workflow.retryFailedAnalysis();
								}}
								disabled={isStartingAnalysis}
							>
								<RefreshCw size={16} strokeWidth={1.5} />
								<span>Retry Failed Images</span>
							</Button>
							<Button
								variant="primary"
								onclick={() => {
									workflow.continueWithSuccessful();
									goto(resolve('/review'));
								}}
								disabled={isStartingAnalysis}
							>
								<span>Continue with Successful</span>
								<ChevronRight size={16} strokeWidth={1.5} />
							</Button>
							<Button
								variant="secondary"
								onclick={() => {
									workflow.removeFailedImages();
									goto(resolve('/review'));
								}}
								disabled={isStartingAnalysis}
							>
								<Trash2 size={16} strokeWidth={1.5} />
								<span>Remove Failed</span>
							</Button>
						</div>
					</div>
				</div>
			</div>
		{/if}

		{#if !showAnalyzingUI && status !== 'partial_analysis' && totalImageCount < maxImages}
			{#if emptyId}
				<div
					role="group"
					aria-label="New item"
					tabindex="-1"
					bind:this={emptyCard}
					class="mb-3 grid grid-cols-[minmax(0,1fr)_minmax(0,1fr)_auto] items-center gap-1 rounded-xl border border-dashed border-neutral-600 bg-neutral-900 py-2 pr-1 pl-2 focus-visible:ring-2 focus-visible:ring-primary-500 sm:gap-3 sm:py-3 sm:pl-3 max-[370px]:[&>button]:px-1"
				>
					<Button variant="secondary" onclick={() => openCamera()}>
						<Camera size={20} />Camera
					</Button>
					<Button
						variant="secondary"
						onclick={() => {
							pickerTarget = emptyId;
							fileInput?.click();
						}}
					>
						<Upload size={20} />Upload
					</Button>
					<button
						type="button"
						aria-label="Delete empty item"
						class="flex min-h-touch min-w-touch items-center justify-center rounded-lg text-neutral-400 hover:bg-error-500/10 hover:text-error-400"
						onclick={() => {
							cancelImports(emptyId);
							emptyId = null;
						}}
					>
						<Trash2 size={18} />
					</button>
				</div>
			{:else}
				<button
					type="button"
					class="mb-3 inline-flex w-full items-center justify-center gap-2 rounded-xl border border-dashed border-neutral-600 bg-neutral-900 py-3 font-medium text-primary-300 hover:border-primary-400 hover:bg-neutral-800"
					onclick={addItem}
				>
					<Plus size={18} />Add Item
				</button>
			{/if}
		{/if}
		{#if images.length > 0}
			<div class="mb-4 space-y-3">
				{#each images as image, index (image.dataUrl)}
					{const photoCount = $derived(1 + (image.additionalFiles?.length ?? 0))}
					{const description = $derived(image.extraInstructions.trim())}
					<div
						role="group"
						aria-label={'Photo group ' + (images.length - index)}
						class="overflow-hidden rounded-xl border border-neutral-700 bg-neutral-900 shadow-sm transition-all hover:border-neutral-600"
					>
						<div class="flex items-center gap-1 py-3 pr-1 pl-2 sm:gap-3 sm:pr-2 sm:pl-3">
							<div
								class="flex shrink-0 gap-1 sm:gap-1.5 {photoCount >= 3
									? 'max-[370px]:gap-0 max-[370px]:-space-x-3'
									: ''}"
							>
								{#each [image.dataUrl, ...(image.additionalDataUrls?.slice(0, 2) ?? [])] as url, i (url)}
									<div
										class="relative overflow-hidden rounded-lg bg-neutral-800 {photoCount >= 3
											? 'h-14 w-10 max-[370px]:size-9 max-[370px]:ring-2 max-[370px]:ring-neutral-900'
											: 'size-14 max-[370px]:size-10'} sm:size-16"
									>
										<img
											src={url}
											alt={i === 0 ? 'Captured ' + (index + 1) : ''}
											class="size-full object-cover"
										/>
										{#if i === 2 && photoCount > 3}
											<span
												aria-hidden="true"
												class="absolute inset-0 flex items-center justify-center bg-neutral-950/60 font-semibold text-neutral-100"
											>
												+{photoCount - 3}
											</span>
										{/if}
									</div>
								{/each}
							</div>
							<div class="min-w-0 flex-1 space-y-0.5 pl-1 sm:pl-0">
								{#if description}
									<p
										class="truncate text-body-sm font-semibold text-neutral-100 sm:text-body"
										title={description}
									>
										{description}
									</p>
								{/if}
								<p
									class={description
										? 'text-caption text-neutral-400'
										: 'text-body-sm text-neutral-300'}
								>
									{photoCount}
									{photoCount === 1 ? 'photo' : 'photos'}
								</p>
								{#if image.separateItems}
									<span
										class="inline-block rounded-md bg-primary-500/15 px-1.5 py-0.5 text-caption font-medium text-primary-300"
									>
										Separate items
									</span>
								{:else if image.assetId}
									<p class="truncate text-caption text-neutral-400" title={image.assetId}>
										ID {image.assetId}
									</p>
								{/if}
							</div>
							<!-- Action buttons / status -->
							<div class="flex items-center gap-1">
								{#if showAnalyzingUI && imageStatuses[index]}
									<!-- Show status icon during analysis -->
									<StatusIcon status={imageStatuses[index]} size="sm" />
								{:else}
									<button
										type="button"
										class="inline-flex min-h-touch min-w-touch items-center justify-center rounded-lg p-2 text-neutral-400 transition-colors hover:bg-neutral-800 hover:text-neutral-200"
										aria-expanded={expandedImages.has(index)}
										aria-label={expandedImages.has(index) ? 'Collapse options' : 'Expand options'}
										onclick={() => toggleImageExpanded(index)}
										disabled={isAnalyzing || status === 'partial_analysis'}
									>
										<ChevronDown
											class="transition-transform duration-200 {expandedImages.has(index)
												? 'rotate-180'
												: ''}"
											size={20}
											strokeWidth={1.5}
										/>
									</button>
									<button
										type="button"
										class="inline-flex min-h-touch min-w-touch items-center justify-center rounded-lg p-2 text-neutral-400 transition-colors hover:bg-error-500/10 hover:text-error-400"
										aria-label="Remove capture card"
										onclick={() => removeImage(index)}
										disabled={isAnalyzing || status === 'partial_analysis'}
									>
										<Trash2 size={18} strokeWidth={1.5} />
									</button>
								{/if}
							</div>
						</div>

						<!-- Expandable options -->
						{#if expandedImages.has(index)}
							<div
								class="mt-0 space-y-3 border-t border-neutral-800 px-3 pt-0 pb-3"
								transition:slide={{ duration: prefersReducedMotion.current ? 0 : 200 }}
							>
								<!-- Separate into multiple items toggle -->
								<div class="flex items-center gap-1">
									<label class="flex cursor-pointer items-center gap-3 pt-3">
										<div class="relative">
											<input
												type="checkbox"
												checked={image.separateItems}
												onchange={(e) =>
													updateImageOption(
														index,
														'separateItems',
														(e.target as HTMLInputElement).checked
													)}
												class="peer sr-only"
												disabled={isAnalyzing || status === 'partial_analysis'}
											/>
											<div
												class="h-6 w-10 rounded-full bg-neutral-700 transition-colors peer-checked:bg-primary-600"
											></div>
											<div
												class="absolute top-1 left-1 size-4 rounded-full bg-neutral-400 transition-all peer-checked:translate-x-4 peer-checked:bg-neutral-100"
											></div>
										</div>
										<span class="text-body-sm text-neutral-200">Separate into multiple items</span>
									</label>
									<InfoTooltip
										text="Analyze each photo independently and identify distinct objects in it. Multiple angles of the same object can create duplicates."
									/>
								</div>
								<!-- Asset ID section -->
								{#if !image.separateItems}
									<div>
										<div class="mb-2 flex items-center gap-0.5">
											<span class="text-body-sm font-medium text-neutral-200">Asset ID</span>
											<InfoTooltip
												text="Enter an asset ID manually or scan a pre-printed QR code. Leave blank for auto-assignment."
											/>
										</div>
										<AssetIdInput
											identity={image.dataUrl}
											value={image.assetId ?? null}
											disabled={isAnalyzing || status === 'partial_analysis'}
											onChange={(value) => updateImageOption(index, 'assetId', value)}
											showLabel={false}
										/>
									</div>
								{/if}

								<!-- Description section -->
								<div>
									<div class="mb-2 flex items-center gap-0.5">
										<span class="text-body-sm font-medium text-neutral-200">Description</span>
										<InfoTooltip
											text="Describe the item(s) to help with identification. You can also paste images from your clipboard here."
										/>
									</div>
									<input
										type="text"
										placeholder="Optional: describe what's in this photo..."
										value={image.extraInstructions}
										oninput={(e) =>
											updateImageOption(
												index,
												'extraInstructions',
												(e.target as HTMLInputElement).value
											)}
										onpaste={(e) => handlePaste(index, e)}
										class="input flex-1 text-body-sm"
										disabled={isAnalyzing || status === 'partial_analysis'}
									/>
								</div>

								<!-- Additional images for this item -->
								<input
									type="file"
									accept="image/jpeg,image/png,image/jpg,image/webp,image/gif,image/heic,image/heif"
									multiple
									bind:this={additionalImageInputs[index]}
									onchange={(e) => handleAdditionalImageSelect(index, e)}
									class="hidden"
								/>
								<input
									type="file"
									accept="image/jpeg,image/png,image/jpg,image/webp,image/gif,image/heic,image/heif"
									capture="environment"
									multiple
									bind:this={additionalCameraInputs[index]}
									onchange={(e) => handleAdditionalImageSelect(index, e)}
									class="hidden"
								/>

								<button
									type="button"
									disabled={isAnalyzing || status === 'partial_analysis'}
									class="min-h-touch text-caption text-neutral-400 hover:text-error-400"
									onclick={() => {
										if (image.additionalFiles?.length) {
											revokeObjectUrl(image.dataUrl);
											workflow.promoteNextPhoto(index);
										} else {
											removeImage(index);
											emptyId ??= createUuidV4();
										}
									}}
								>
									Remove first photo
								</button>
								<!-- Additional photos section -->
								<div class="border-t border-neutral-800/50 pt-3">
									<div class="mb-2 flex items-center gap-0.5">
										<span class="text-body-sm font-medium text-neutral-200">Additional photos</span>
										<InfoTooltip
											text="Add close-ups, labels, serial numbers, different angles, invoices, receipts, etc."
										/>
									</div>

									<!-- Buttons first -->
									<div class="mb-3 flex gap-2">
										<button
											type="button"
											class="flex flex-1 items-center justify-center gap-2 rounded-lg border border-dashed border-neutral-600 px-3 py-2.5 transition-all hover:border-primary-500/50 hover:bg-primary-500/5"
											onclick={() => openCamera(index)}
											disabled={isAnalyzing || status === 'partial_analysis'}
										>
											<Camera class="text-neutral-400" size={16} strokeWidth={1.5} />
											<span class="text-caption font-medium text-neutral-400">Camera</span>
										</button>
										<button
											type="button"
											class="flex flex-1 items-center justify-center gap-2 rounded-lg border border-dashed border-neutral-600 px-3 py-2.5 transition-all hover:border-primary-500/50 hover:bg-primary-500/5"
											onclick={() => additionalImageInputs[index]?.click()}
											disabled={isAnalyzing || status === 'partial_analysis'}
										>
											<Upload class="text-neutral-400" size={16} strokeWidth={1.5} />
											<span class="text-caption font-medium text-neutral-400">Upload</span>
										</button>
									</div>

									{#if image.additionalDataUrls && image.additionalDataUrls.length > 0}
										<!-- Gallery below buttons -->
										<div class="mb-2 flex items-center gap-2">
											<Image class="text-primary-400" size={16} strokeWidth={1.5} />
											<span class="text-body-sm font-medium text-neutral-200">
												{image.additionalDataUrls.length} additional photo{image.additionalDataUrls
													.length !== 1
													? 's'
													: ''}
											</span>
										</div>
										<div class="-mx-1 flex scrollbar-thin gap-2 overflow-x-auto px-1 pb-2">
											{#each image.additionalDataUrls as additionalUrl (additionalUrl)}
												{const additionalIndex = $derived(
													image.additionalDataUrls.indexOf(additionalUrl)
												)}
												<div
													class="group relative size-20 shrink-0 overflow-hidden rounded-xl bg-neutral-800 ring-1 ring-neutral-700"
												>
													<img
														src={additionalUrl}
														alt="Additional {additionalIndex + 1}"
														class="size-full object-cover"
													/>
													<button
														type="button"
														class="absolute top-1 right-1 flex size-6 items-center justify-center rounded-full bg-neutral-950/70 transition-all group-hover:opacity-100 hover:bg-error-600 focus-visible:opacity-100 [@media(hover:hover)]:opacity-0"
														aria-label="Remove additional image"
														onclick={() => removeAdditionalImage(index, additionalIndex)}
														disabled={isAnalyzing || status === 'partial_analysis'}
													>
														<X class="text-neutral-100" size={14} strokeWidth={2.5} />
													</button>
													<div
														class="absolute bottom-1 left-1 rounded bg-neutral-950/70 px-1.5 py-0.5 text-xxs font-medium text-neutral-100"
													>
														{additionalIndex + 1}
													</div>
												</div>
											{/each}
										</div>
									{/if}
								</div>
							</div>
						{/if}
					</div>
				{/each}
			</div>
		{/if}
		<!-- Hidden file inputs -->
		<input
			type="file"
			accept="image/jpeg,image/png,image/jpg,image/webp,image/gif,image/heic,image/heif"
			multiple
			bind:this={fileInput}
			onchange={handleFileSelect}
			class="hidden"
		/>
		<input
			type="file"
			accept="image/jpeg,image/png,image/jpg,image/webp,image/gif,image/heic,image/heif"
			capture="environment"
			bind:this={cameraInput}
			onchange={handleFileSelect}
			class="hidden"
		/>
	{/if}
</div>

{#if reviewPreview || images.length > 0 || imports.size > 0}
	<div
		class="fixed inset-x-0 bottom-nav-offset z-40 border-t border-neutral-800 bg-neutral-950/95 p-4 backdrop-blur-lg"
	>
		<AppContainer>
			{#if reviewPreview}
				<Button variant="primary" full onclick={() => goto(resolve('/review'))}>
					<span>Return to Review</span>
					<ChevronRight size={20} strokeWidth={1.5} />
				</Button>
			{:else if showAnalyzingUI && isAnalyzing}
				<Button variant="secondary" full onclick={cancelAnalysis}>
					<X size={20} strokeWidth={1.5} />
					<span>Cancel Analysis</span>
				</Button>
			{:else if !showAnalyzingUI && imports.size > 0}
				<Button variant="secondary" full onclick={() => cancelImports()}>
					<X size={20} strokeWidth={1.5} />
					<span>Cancel photo import</span>
				</Button>
			{:else if !showAnalyzingUI}
				<Button
					variant="primary"
					full
					disabled={status === 'partial_analysis' || images.length === 0 || isStartingAnalysis}
					onclick={startAnalysis}
				>
					{#if isStartingAnalysis}
						<span>Starting...</span>
					{:else}
						<span>Analyze with AI</span>
					{/if}
				</Button>
			{/if}
		</AppContainer>
	</div>
{/if}

{#if cameraTarget}
	<CameraCapture
		remaining={maxImages - totalImageCount}
		onCapture={(file, signal) =>
			acceptFiles([file], {
				cardId: cameraTarget?.cardId,
				cameraSignal: signal,
			})}
		onRemove={removeCameraPhoto}
		onClose={() => (cameraTarget = null)}
		onUseFilePicker={chooseFileInsteadOfCamera}
	/>
{/if}
