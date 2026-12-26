<script lang="ts">
	import Folder from '@lucide/svelte/icons/folder';
	import Search from '@lucide/svelte/icons/search';
	import Package from '@lucide/svelte/icons/package';
	import Check from '@lucide/svelte/icons/check';
	import X from '@lucide/svelte/icons/x';
	import { SvelteMap } from 'svelte/reactivity';
	import { items as itemsApi, type BlobUrlResult } from '#lib/api';
	import { showToast } from '#lib/stores/ui.svelte';
	import { createLogger } from '#lib/utils/logger';
	import type { ItemSummary, Location } from '#lib/types';
	import Button from './Button.svelte';
	import Loader from './Loader.svelte';
	import Modal from './Modal.svelte';

	const log = createLogger({ prefix: 'ItemPicker' });

	interface Props {
		locationId: string;
		containers: Location[];
		quantityLabel: (id: string) => string;
		onSelectLocation: (location: Location) => void;
		currentItemId?: string | null;
		onSelect: (id: string, name: string) => void;
		onClose: () => void;
	}

	let {
		containers,
		quantityLabel,
		onSelectLocation,
		locationId,
		currentItemId = null,
		onSelect,
		onClose,
	}: Props = $props();

	let isLoading = $state(true);
	let items = $state<ItemSummary[]>([]);
	// Local selection can override the parent until the parent prop changes.
	let selectedItemId = $derived(currentItemId);
	let searchQuery = $state('');
	const filters = ['All', 'Locations', 'Items'] as const;
	type Filter = (typeof filters)[number];
	const storageKey = 'hbc-container-filter';
	function savedFilter(): Filter {
		try {
			const saved = localStorage.getItem(storageKey);
			if (saved === 'Items' || saved === 'Locations') return saved;
		} catch {
			/* Storage may be blocked. */
		}
		return 'All';
	}
	let filter = $state<Filter>(savedFilter());
	let results: HTMLDivElement;
	function changeFilter(next: Filter) {
		filter = next;
		results.scrollTop = 0;
		try {
			localStorage.setItem(storageKey, next);
		} catch {
			/* Keep this selection in memory. */
		}
	}
	let matching = $derived(
		filter === 'Items'
			? []
			: containers.filter((row) =>
					row.name.toLowerCase().includes(searchQuery.trim().toLowerCase())
				)
	);
	let includeItems = $derived(filter !== 'Locations');
	// Store fetched thumbnail results with their revoke functions (itemId -> BlobUrlResult)
	let thumbnailResults = new SvelteMap<string, BlobUrlResult>();

	// Helper to get thumbnail URL for an item
	function getThumbnailUrl(item: ItemSummary): string | null {
		return thumbnailResults.get(item.id)?.url ?? null;
	}

	// Filtered items based on search
	let filteredItems = $derived(
		searchQuery.trim() === ''
			? items
			: items.filter((item) => item.name.toLowerCase().includes(searchQuery.toLowerCase()))
	);

	// Each location load owns its requests and thumbnail URLs. Effect cleanup runs
	// synchronously when the location changes and when the modal is destroyed.
	$effect(() => {
		if (!includeItems) return;
		const requestedLocationId = locationId;
		const controller = new AbortController();
		log.debug('Loading items for location:', requestedLocationId);
		void loadItems(requestedLocationId, controller);

		return () => {
			controller.abort();
			for (const result of thumbnailResults.values()) {
				result.revoke();
			}
			thumbnailResults.clear();
			items = [];
		};
	});

	function isCurrentRequest(controller: AbortController): boolean {
		return !controller.signal.aborted;
	}

	async function loadItems(requestedLocationId: string, controller: AbortController) {
		isLoading = true;
		items = [];
		try {
			const loadedItems = await itemsApi.list(requestedLocationId, controller.signal);
			if (!isCurrentRequest(controller)) return;
			items = loadedItems;
			isLoading = false;
			log.debug(`Loaded ${items.length} items`);
			// Fetch thumbnails for items that have them
			await loadThumbnails(loadedItems, controller);
		} catch (error) {
			if (
				!isCurrentRequest(controller) ||
				(error instanceof Error && error.name === 'AbortError')
			) {
				return;
			}
			log.error('Failed to load items', error);
			showToast('Failed to load items', 'error');
			items = [];
		} finally {
			if (isCurrentRequest(controller)) isLoading = false;
		}
	}

	async function loadThumbnails(itemsList: ItemSummary[], controller: AbortController) {
		const itemsWithThumbnails = itemsList.filter((item) => item.thumbnailId);
		if (itemsWithThumbnails.length === 0) return;

		log.debug(`Fetching ${itemsWithThumbnails.length} thumbnails`);

		// Register each result as soon as it completes so cleanup always owns it.
		for (
			let start = 0;
			start < itemsWithThumbnails.length && isCurrentRequest(controller);
			start += 6
		) {
			await Promise.all(
				itemsWithThumbnails.slice(start, start + 6).map(async (item) => {
					try {
						const result = await itemsApi.getThumbnail(
							item.id,
							item.thumbnailId!,
							controller.signal
						);
						if (!isCurrentRequest(controller)) {
							result.revoke();
							return;
						}
						const existing = thumbnailResults.get(item.id);
						if (existing) existing.revoke();
						thumbnailResults.set(item.id, result);
					} catch (error) {
						if (
							!isCurrentRequest(controller) ||
							(error instanceof Error && error.name === 'AbortError')
						) {
							return;
						}
						// Log other errors but continue - missing thumbnails are not critical
						log.debug(`Failed to load thumbnail for item ${item.id}:`, error);
					}
				})
			);
		}
		if (isCurrentRequest(controller)) log.debug(`Loaded ${thumbnailResults.size} thumbnails`);
	}

	function selectItem(item: ItemSummary) {
		selectedItemId = item.id;
		onSelect(item.id, item.name);
		onClose();
	}

	function clearSelection() {
		onSelect('', '');
		onClose();
	}
</script>

<Modal open={true} title="Select Container" onclose={onClose}>
	<!-- Search -->
	<div class="mb-4">
		<div class="relative">
			<div class="pointer-events-none absolute inset-y-0 left-0 flex items-center pl-3">
				<Search class="text-neutral-500" size={20} strokeWidth={1.5} />
			</div>
			<input
				type="text"
				placeholder="Search containers..."
				aria-label="Search containers"
				bind:value={searchQuery}
				class="input-with-icon"
			/>
		</div>
	</div>

	<div
		class="mb-3 flex gap-1 rounded-xl bg-neutral-950 p-1"
		role="group"
		aria-label="Container type"
	>
		{#each filters as choice (choice)}
			<button
				type="button"
				class="min-h-touch flex-1 rounded-lg text-body-sm font-medium {filter === choice
					? 'bg-primary-500/20 text-primary-400'
					: 'text-neutral-400 hover:bg-neutral-800'}"
				aria-pressed={filter === choice}
				onclick={() => changeFilter(choice)}
			>
				{choice}
			</button>
		{/each}
	</div>
	<div class="max-h-64 space-y-2 overflow-y-auto" bind:this={results}>
		{#each matching as row (row.id)}
			<button type="button" class="selectable-item" onclick={() => onSelectLocation(row)}>
				<span
					class="flex size-14 shrink-0 items-center justify-center rounded-lg bg-primary-500/10 text-primary-400"
				>
					<Folder size={24} />
				</span>
				<span class="min-w-0 flex-1">
					<span class="block truncate font-medium text-neutral-100">{row.name}</span>
					<span class="block truncate text-body-sm text-neutral-400">
						{quantityLabel(row.id) || row.description}
					</span>
				</span>
			</button>
		{/each}
		{#if includeItems && isLoading}
			<div class="flex items-center justify-center py-6"><Loader size="lg" /></div>
		{:else if !matching.length && (!includeItems || !filteredItems.length)}
			<div class="py-6 text-center text-neutral-400">
				<p>
					{searchQuery
						? 'No matching containers'
						: filter === 'Locations'
							? 'No child locations'
							: filter === 'Items'
								? 'No items in this location'
								: 'No containers in this location'}
				</p>
				{#if filter !== 'All'}<button
						type="button"
						class="min-h-touch text-primary-400"
						onclick={() => changeFilter('All')}
					>
						Show all
					</button>{/if}
			</div>
		{:else if includeItems}
			{#each filteredItems as item (item.id)}
				{const thumbnailUrl = $derived(getThumbnailUrl(item))}
				<button
					type="button"
					class="selectable-item {selectedItemId === item.id ? 'selectable-item-selected' : ''}"
					onclick={() => selectItem(item)}
				>
					<!-- Thumbnail -->
					<div class="size-14 shrink-0 overflow-hidden rounded-lg bg-neutral-700">
						{#if thumbnailUrl}
							<img src={thumbnailUrl} alt="" class="size-full object-cover" />
						{:else}
							<div class="flex size-full items-center justify-center">
								<Package class="text-neutral-400" size={28} strokeWidth={1} />
							</div>
						{/if}
					</div>

					<div class="min-w-0 flex-1">
						<p class="truncate font-medium text-neutral-100">
							{item.name}
						</p>
						<p class="text-body-sm text-neutral-400">
							Quantity: {item.quantity}
						</p>
					</div>

					{#if selectedItemId === item.id}
						<div class="flex size-6 items-center justify-center text-primary-400">
							<Check class="text-primary-400" size={20} strokeWidth={2.5} />
						</div>
					{/if}
				</button>
			{/each}
		{/if}
	</div>

	{#snippet footer()}
		{#if currentItemId}
			<Button variant="secondary" onclick={clearSelection}>
				<X size={20} strokeWidth={1.5} />
				<span>Clear Selection</span>
			</Button>
		{/if}
		<Button variant="ghost" onclick={onClose}>
			<span>Cancel</span>
		</Button>
	{/snippet}
</Modal>
