<script lang="ts">
	import { goto } from '$app/navigation';
	import { resolve } from '$app/paths';
	import { onMount } from 'svelte';
	import Check from '@lucide/svelte/icons/check';
	import Camera from '@lucide/svelte/icons/camera';
	import MapPin from '@lucide/svelte/icons/map-pin';
	import Eye from '@lucide/svelte/icons/eye';
	import { resetLocationState } from '#lib/stores/locations.svelte';
	import { scanWorkflow } from '#lib/workflows/scan.svelte';
	import { routeGuards } from '#lib/utils/routeGuard';
	import { getInitPromise } from '#lib/services/bootstrap';
	import Button from '#lib/components/Button.svelte';
	import CreatedItemsModal from '#lib/components/CreatedItemsModal.svelte';

	const workflow = scanWorkflow;

	// Get submission result
	const result = $derived(workflow.submissionResult);
	const hasIncompleteItems = $derived(
		Object.values(workflow.state.itemStatuses).some((status) => status === 'partial_success')
	);
	const failed = $derived(
		Object.values(workflow.state.itemStatuses).filter((s) => s === 'failed').length
	);
	const unknown = $derived(
		Object.values(workflow.state.itemStatuses).filter((s) => s === 'unknown').length
	);
	const unfinished = $derived(failed + unknown > 0);
	const heading = $derived(
		unfinished ? 'Partially submitted' : hasIncompleteItems ? 'Items need attention' : 'Success!'
	);
	const downloads = new WeakMap<File, string>();
	const urls: string[] = [];
	function downloadPhoto(file: File) {
		const link = document.createElement('a');
		let url = downloads.get(file);
		if (!url) {
			url = URL.createObjectURL(file);
			urls.push(url);
			downloads.set(file, url);
		}
		link.href = url;
		link.download = file.name;
		link.click();
	}
	const submissionErrors = $derived(workflow.state.submissionErrors);

	// Animation state - stop ping after a few cycles
	let showPing = $state(true);

	// Modal state
	let showItemsModal = $state(false);

	// Apply route guard: requires a saved result
	onMount(() => {
		let disposed = false;
		let pingTimeout: ReturnType<typeof setTimeout> | undefined;
		void initialize();
		return () => {
			disposed = true;
			clearTimeout(pingTimeout);
			for (const url of urls) URL.revokeObjectURL(url);
		};

		async function initialize() {
			// Wait for auth initialization to complete to avoid race conditions
			// where we check isAuthenticated before initializeAuth clears expired tokens
			await getInitPromise();

			if (disposed || !routeGuards.success()) return;

			// Stop the ping animation after 3 seconds
			pingTimeout = setTimeout(() => {
				showPing = false;
			}, 3000);
		}
	});

	function canLeaveResults() {
		return (
			!hasIncompleteItems ||
			confirm(
				'Starting a new scan clears the saved draft and its photos. Have you saved everything you need?'
			)
		);
	}
	function scanMore() {
		if (!canLeaveResults()) return;
		// Keep location, start new scan
		workflow.startNew();
		goto(resolve('/capture'));
	}

	function startOver() {
		if (!canLeaveResults()) return;
		// Reset everything including location selection UI
		workflow.reset();
		resetLocationState();
		goto(resolve('/location'));
	}

	function handleParentSelected(id: string, name: string) {
		if (!canLeaveResults()) return;
		// Set the selected item as parent for next scan
		workflow.setParentItem(id, name);
		// Start new scan with parent set
		workflow.startNew();
		goto(resolve('/capture'));
	}
</script>

<svelte:head>
	<title>{result ? heading : 'Scan'} - Homebox Companion</title>
</svelte:head>

{#if result}
	<div class="flex min-h-[60vh] animate-in flex-col items-center justify-center px-4 text-center">
		{#if !unfinished && !hasIncompleteItems}
			<!-- Success animation with animated checkmark -->
			<div class="relative mb-8 size-28">
				<!-- Ping animation (stops after 3 seconds) -->
				{#if showPing}
					<div class="absolute inset-0 animate-ping rounded-full bg-success-500/20"></div>
				{/if}
				<!-- Outer glow ring - scales in -->
				<div class="success-scale absolute inset-0 rounded-full bg-success-500/10"></div>
				<!-- Inner circle - scales in with slight delay -->
				<div
					class="success-scale absolute inset-2 rounded-full bg-success-500/20 animation-delay-100"
				></div>
				<!-- Checkmark icon with draw animation -->
				<div
					class="success-scale absolute inset-0 flex items-center justify-center animation-delay-150"
				>
					<Check class="checkmark-draw size-14 text-success-500" strokeWidth={2.5} />
				</div>
			</div>
		{/if}
		<h2 class="mb-3 text-h1 text-neutral-100">
			{heading}
		</h2>

		{#if hasIncompleteItems}
			<div
				class="mb-6 w-full max-w-sm rounded-xl border border-warning-500/30 bg-warning-500/10 p-4 text-left text-body-sm text-warning-300"
				role="status"
			>
				<p>
					Choose <strong>See Items</strong> and open the saved record in Homebox to finish missing details
					or photos. You can leave the other items as they are.
				</p>
				{#if workflow.saveState === 'error'}<p>
						Draft could not be saved. Download your photos before leaving.
					</p>{/if}
				{#each workflow.state.confirmedItems as item, i (i)}
					{#if workflow.state.itemStatuses[i] === 'partial_success'}
						{#each [item.originalFile, ...(item.additionalImages ?? [])] as photo, j (j)}
							{#if photo}
								<Button variant="secondary" full onclick={() => downloadPhoto(photo)}>
									Download {item.name} photo {j + 1}
								</Button>
							{/if}
						{/each}
					{/if}
				{/each}
				{#if submissionErrors.length > 0}
					<ul class="mt-2 list-inside list-disc space-y-2">
						{#each submissionErrors as error, index (index)}
							<li>{error}</li>
						{/each}
					</ul>
				{/if}
			</div>
		{/if}

		{#if unfinished}
			<div class="mb-6 space-y-2 text-warning-300">
				{#if failed}<p>{failed} failed.</p>{/if}
				{#if unknown}<p>{unknown} unconfirmed.</p>{/if}
				<Button variant="secondary" onclick={() => goto(resolve('/summary'))}>
					Review unfinished items
				</Button>
			</div>
		{/if}
		<p class="mb-6 text-body text-neutral-300">
			{result.itemCount} item{result.itemCount !== 1 ? 's' : ''} added to {result.locationName}
		</p>

		<!-- Statistics card -->
		<div class="mb-8 w-full max-w-sm rounded-2xl border border-neutral-700 bg-neutral-900 p-4">
			<div class="grid grid-cols-2 gap-4 text-center">
				<div>
					<div class="text-2xl font-bold text-primary-400">
						{result.itemCount}
					</div>
					<div class="text-caption text-neutral-500">
						Item{result.itemCount !== 1 ? 's' : ''}
					</div>
				</div>
				{#if !hasIncompleteItems}
					<div>
						<div class="text-2xl font-bold text-primary-400">
							{result.photoCount}
						</div>
						<div class="text-caption text-neutral-500">
							Photo{result.photoCount !== 1 ? 's' : ''}
						</div>
					</div>
				{/if}
			</div>
		</div>
		<!-- Action buttons -->
		<div class="w-full max-w-sm space-y-3">
			<!-- Scan more (with location context) -->
			<Button variant="primary" full onclick={scanMore}>
				<Camera size={20} strokeWidth={1.5} />
				<span>
					{#if workflow.state.parentItemName}
						Scan More in {workflow.state.parentItemName}
					{:else if result?.locationName}
						Scan More in {result.locationName}
					{:else}
						Scan More Items
					{/if}
				</span>
			</Button>

			<!-- Change location -->
			<Button variant="secondary" full onclick={startOver}>
				<MapPin size={20} strokeWidth={1.5} />
				<span>Choose New Location</span>
			</Button>

			<!-- See Items (view created items with details) -->
			{#if result?.createdItems && result.createdItems.length > 0}
				<Button variant="secondary" full onclick={() => (showItemsModal = true)}>
					<Eye size={20} strokeWidth={1.5} />
					<span>See Items</span>
				</Button>
			{/if}
		</div>
	</div>
{/if}
{#if showItemsModal && result?.createdItems}
	<CreatedItemsModal
		items={result.createdItems}
		bind:open={showItemsModal}
		onclose={() => (showItemsModal = false)}
		onScanSubItems={handleParentSelected}
	/>
{/if}
