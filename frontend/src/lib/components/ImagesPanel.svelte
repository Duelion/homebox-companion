<script lang="ts">
	import { validateCaptureImage } from '#lib/utils/validateCaptureImage';
	import { onMount } from 'svelte';
	import { slide } from 'svelte/transition';
	import { prefersReducedMotion } from 'svelte/motion';
	import { showToast } from '#lib/stores/ui.svelte';
	import { createObjectUrlManager } from '#lib/utils/objectUrl';
	import { shouldUseInPageCamera } from '#lib/utils/cameraCapture';
	import CameraCapture from '#lib/components/CameraCapture.svelte';
	import Camera from '@lucide/svelte/icons/camera';
	import Upload from '@lucide/svelte/icons/upload';
	import ChevronDown from '@lucide/svelte/icons/chevron-down';
	import ImageIcon from '@lucide/svelte/icons/image';
	import X from '@lucide/svelte/icons/x';
	import SquarePen from '@lucide/svelte/icons/square-pen';

	interface Props {
		images: File[];
		importing: boolean;
		customThumbnail?: string;
		onCustomThumbnailClear?: () => void;
		expanded: boolean;
		onToggle: () => void;
		/** Maximum file size in MB (default: 10) */
		maxFileSizeMb?: number;
		/** Maximum number of images (optional, no limit if not provided) */
		maxImages?: number;
	}

	let {
		images = $bindable(),
		importing = $bindable(),
		customThumbnail,
		onCustomThumbnailClear,
		expanded,
		onToggle,
		maxFileSizeMb = 10,
		maxImages,
	}: Props = $props();

	let fileInput: HTMLInputElement;
	let cameraInput: HTMLInputElement;

	// Object URL manager for cleanup
	const urlManager = createObjectUrlManager();
	let importGeneration = 0;

	function cancelImport() {
		importGeneration++;
		importing = false;
	}

	// Sync object URLs when images change (cleanup removed files only)
	$effect(() => {
		urlManager.sync(images);
	});

	// Validate props on mount and cleanup URLs on unmount
	onMount(() => {
		if (maxFileSizeMb <= 0) {
			throw new Error('maxFileSizeMb must be positive');
		}
		if (maxImages !== undefined && maxImages < 0) {
			throw new Error('maxImages must be non-negative');
		}
		return () => {
			cancelImport();
			urlManager.cleanup();
		};
	});

	// Desktop browsers have no camera app to hand off to, so they get the in-page camera.
	let showCamera = $state(false);

	function openCamera() {
		if (!shouldUseInPageCamera()) cameraInput.click();
		else if (maxImages !== undefined && images.length >= maxImages)
			showToast(`Maximum ${maxImages} images allowed`, 'warning');
		else showCamera = true;
	}

	async function handleAddImages(e: Event) {
		const input = e.target as HTMLInputElement;
		const files = Array.from(input.files ?? []);
		input.value = '';
		if (importing || !files.length) return;
		const generation = ++importGeneration;
		importing = true;
		try {
			for (const file of files) {
				if (maxImages !== undefined && images.length >= maxImages) {
					showToast(`Maximum ${maxImages} images allowed`, 'warning');
					break;
				}
				try {
					const image = await validateCaptureImage(file, maxFileSizeMb);
					if (generation !== importGeneration) return;
					images = [...images, image];
				} catch (error) {
					if (generation !== importGeneration) return;
					showToast(
						error instanceof Error ? error.message : 'Could not read the photo.',
						'warning'
					);
				}
			}
		} finally {
			if (generation === importGeneration) importing = false;
		}
	}

	/** Add the files within the limits and return the last rejection, if any. */
	function addImages(files: File[]): string | undefined {
		let rejection: string | undefined;
		for (const file of files) {
			// Check max images limit if provided
			if (maxImages !== undefined && images.length >= maxImages) {
				rejection = `Maximum ${maxImages} images allowed`;
				showToast(rejection, 'warning');
				break;
			}

			// Check file size
			if (file.size > maxFileSizeMb * 1024 * 1024) {
				rejection = `${file.name} is too large (max ${maxFileSizeMb}MB)`;
				showToast(rejection, 'warning');
				continue;
			}
			images = [...images, file];
		}
		return rejection;
	}

	function removeImage(index: number) {
		images = images.filter((_, i) => i !== index);
		// If removing the primary image (index 0) and there's a custom thumbnail, clear it
		if (index === 0 && customThumbnail && onCustomThumbnailClear) {
			onCustomThumbnailClear();
		}
	}

	function getThumbnailUrl(file: File, index: number): string {
		// Show custom thumbnail for the first image if it exists
		if (index === 0 && customThumbnail) {
			return customThumbnail;
		}
		return urlManager.getUrl(file);
	}
</script>

<!-- Reusable snippet for Camera/Upload buttons to avoid duplication -->
{#snippet addPhotoButtons()}
	<div class="flex gap-2">
		<button
			type="button"
			class="flex flex-1 items-center justify-center gap-2 rounded-lg border border-dashed border-neutral-700/40 px-3 py-2.5 transition-all hover:border-primary-500/40 hover:bg-primary-500/5"
			disabled={importing}
			onclick={openCamera}
		>
			<Camera class="text-neutral-400" size={16} strokeWidth={1.5} />
			<span class="text-caption font-medium text-neutral-400">Camera</span>
		</button>
		<button
			type="button"
			class="flex flex-1 items-center justify-center gap-2 rounded-lg border border-dashed border-neutral-700/40 px-3 py-2.5 transition-all hover:border-primary-500/40 hover:bg-primary-500/5"
			disabled={importing}
			onclick={() => fileInput.click()}
		>
			<Upload class="text-neutral-400" size={16} strokeWidth={1.5} />
			<span class="text-caption font-medium text-neutral-400"
				>{importing ? 'Loading…' : 'Upload'}</span
			>
		</button>
	</div>
{/snippet}

<input
	type="file"
	accept="image/jpeg,image/png,image/jpg,image/webp,image/heic,image/heif"
	multiple
	bind:this={fileInput}
	onchange={handleAddImages}
	class="hidden"
/>
<input
	type="file"
	accept="image/jpeg,image/png,image/jpg,image/webp,image/heic,image/heif"
	capture="environment"
	multiple
	bind:this={cameraInput}
	onchange={handleAddImages}
	class="hidden"
/>

<div class="border-t border-neutral-700 pt-4">
	<button
		type="button"
		class="mb-3 flex w-full items-center gap-2 text-body-sm text-neutral-400 transition-colors hover:text-neutral-100"
		onclick={onToggle}
	>
		<ChevronDown
			class="transition-transform {expanded ? 'rotate-180' : ''}"
			size={16}
			strokeWidth={1.5}
		/>
		<span class="font-medium">Attached Photos</span>
		{#if images.length > 0}
			<span class="ml-auto rounded-full bg-neutral-800 px-2 py-0.5 text-caption"
				>{images.length}</span
			>
		{/if}
	</button>

	{#if importing}
		<button type="button" class="min-h-touch text-body-sm text-primary-400" onclick={cancelImport}>
			Cancel photo import
		</button>
	{/if}
	{#if expanded}
		<div transition:slide={{ duration: prefersReducedMotion.current ? 0 : 200 }}>
			{#if images.length > 0}
				<!-- Has images: show gallery strip -->
				<div class="mb-3 flex items-center gap-2">
					<ImageIcon class="text-primary-300" size={16} />
					<span class="text-body-sm font-medium text-neutral-200">
						{images.length} photo{images.length !== 1 ? 's' : ''}
					</span>
				</div>

				<!-- Thumbnail gallery -->
				<div class="scrollbar-thin -mx-1 flex gap-2 overflow-x-auto px-1 pb-2">
					{#each images as img, index (`${img.name}-${img.size}-${index}`)}
						<div
							class="group relative shrink-0 overflow-hidden rounded-xl bg-neutral-700 ring-1 ring-neutral-100/10 size-20"
						>
							<img
								src={getThumbnailUrl(img, index)}
								alt="Photo {index + 1}"
								class="object-cover size-full"
							/>
							<button
								type="button"
								class="absolute right-1 top-1 flex items-center justify-center rounded-full bg-neutral-950/70 [@media(hover:hover)]:opacity-0 focus-visible:opacity-100 transition-all hover:bg-error-500 group-hover:opacity-100 size-6"
								aria-label="Remove image"
								onclick={() => removeImage(index)}
							>
								<X class="text-neutral-100" size={14} strokeWidth={2.5} />
							</button>
							<div
								class="absolute bottom-1 left-1 rounded bg-neutral-950/60 px-1.5 py-0.5 text-xxs font-medium text-neutral-100"
							>
								{#if index === 0}
									{#if customThumbnail}
										<span class="flex items-center gap-0.5">
											<SquarePen size={10} />
											Edited
										</span>
									{:else}
										Primary
									{/if}
								{:else}
									{index + 1}
								{/if}
							</div>
						</div>
					{/each}
				</div>

				<!-- Add more buttons below gallery -->
				<div class="mt-2">
					{@render addPhotoButtons()}
				</div>
			{:else}
				<!-- Empty state: compact add buttons (same style as when photos exist) -->
				<p class="mb-2 text-caption text-neutral-500">
					Add labels, serial numbers, different angles
				</p>
				{@render addPhotoButtons()}
			{/if}
		</div>
	{/if}
</div>

{#if showCamera}
	<CameraCapture
		remaining={maxImages === undefined ? undefined : maxImages - images.length}
		onCapture={(file) => addImages([file])}
		onRemove={(file) => {
			const index = images.indexOf(file);
			if (index !== -1) removeImage(index);
		}}
		onClose={() => (showCamera = false)}
		onUseFilePicker={() => {
			showCamera = false;
			fileInput.click();
		}}
	/>
{/if}
