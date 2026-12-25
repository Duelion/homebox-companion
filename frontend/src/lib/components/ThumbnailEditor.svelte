<script lang="ts">
	import { fromAction } from 'svelte/attachments';
	import { onMount } from 'svelte';
	import { modalDialog } from '#lib/actions/dialog';
	import X from '@lucide/svelte/icons/x';
	import Search from '@lucide/svelte/icons/search';
	import RotateCcw from '@lucide/svelte/icons/rotate-ccw';
	import RotateCw from '@lucide/svelte/icons/rotate-cw';
	import Check from '@lucide/svelte/icons/check';
	import Button from './Button.svelte';
	import type { ThumbnailTransform } from '#lib/types';
	import { CANVAS_COLORS } from '#lib/utils/canvas-colors';

	interface Props {
		images: { file: File; dataUrl: string }[];
		itemName: string;
		initialTransform?: ThumbnailTransform;
		onSave: (dataUrl: string, sourceImageIndex: number, transform: ThumbnailTransform) => void;
		onClose: () => void;
	}

	let { images, itemName, initialTransform, onSave, onClose }: Props = $props();

	let canvas: HTMLCanvasElement;
	let ctx: CanvasRenderingContext2D | null = null;
	let mountFrame: number | undefined;
	let renderFrame: number | undefined;
	let pendingImage: HTMLImageElement | null = null;
	let disposed = false;
	let hasRequestedImage = false;
	let hasLoadedImage = false;

	// Selected image
	let selectedImageIndex = $state(0);
	let loadedImage = $state<HTMLImageElement | null>(null);
	let isImageLoading = $state(true);
	let imageError = $state<string | null>(null);

	// Transform state
	// Offset is in the ROTATED coordinate space (relative to crop center after rotation)
	let scale = $state(1);
	let rotation = $state(0); // in degrees
	let offsetX = $state(0);
	let offsetY = $state(0);

	// Responsive canvas size (340-480px based on viewport)
	let canvasSize = $state(340);

	// Crop area (square, centered) - scales with canvas
	let CROP_SIZE = $derived(Math.round(canvasSize * 0.706)); // ~240/340 ratio
	let cropCenterX = $derived(canvasSize / 2);
	let cropCenterY = $derived(canvasSize / 2);

	// Touch/mouse state
	let isDragging = $state(false);
	let lastX = 0;
	let lastY = 0;
	let lastTouchDistance = 0;
	let lastTouchAngle = 0;

	// Scale limits
	// minScale is dynamic - calculated per image so crop square touches image edges at slider=0
	let minScale = $state(0.1);
	const MAX_SCALE = 5; // 500% max zoom
	const MIN_ROTATION = -180;
	const MAX_ROTATION = 180;

	// Logarithmic slider conversion functions
	// This makes zoom feel linear to users (same slider distance = same perceived zoom change)
	// Formula: scale = minScale * (MAX_SCALE/minScale)^sliderPosition
	function scaleToSlider(s: number): number {
		// Convert actual scale to slider position (0-1)
		const logBase = MAX_SCALE / minScale;
		return Math.log(s / minScale) / Math.log(logBase);
	}

	function sliderToScale(sliderValue: number): number {
		// Convert slider position (0-1) to actual scale
		const logBase = MAX_SCALE / minScale;
		return minScale * Math.pow(logBase, sliderValue);
	}

	// For zoom slider
	let zoomSliderValue = $derived(scaleToSlider(scale));

	// Convert screen-space delta to rotated-space delta (for panning)
	function screenToRotatedSpace(dx: number, dy: number): { rdx: number; rdy: number } {
		// The canvas can shrink to fit a narrow viewport; map CSS pixels to canvas pixels.
		const displayScale = canvas.width / canvas.getBoundingClientRect().width;
		dx *= displayScale;
		dy *= displayScale;
		const rad = (-rotation * Math.PI) / 180;
		return {
			rdx: dx * Math.cos(rad) - dy * Math.sin(rad),
			rdy: dx * Math.sin(rad) + dy * Math.cos(rad),
		};
	}

	onMount(() => {
		// Calculate responsive canvas size based on viewport width
		// Use most of the available width for a larger working area
		const viewportWidth = window.innerWidth;
		if (viewportWidth >= 640) {
			canvasSize = Math.min(480, viewportWidth - 80);
		} else {
			// On small screens, use more width for a bigger canvas
			canvasSize = Math.min(440, viewportWidth - 32);
		}

		// Wait for next tick to ensure canvas dimensions are set
		mountFrame = requestAnimationFrame(() => {
			if (disposed) return;
			ctx = canvas.getContext('2d');
			// Load from initial transform's image index if available, otherwise first image
			const startIndex = initialTransform?.sourceImageIndex ?? 0;
			if (!hasRequestedImage) loadImage(startIndex);
			else render();
		});
		return () => {
			disposed = true;
			if (mountFrame !== undefined) cancelAnimationFrame(mountFrame);
			if (renderFrame !== undefined) cancelAnimationFrame(renderFrame);
			if (pendingImage) {
				pendingImage.onload = null;
				pendingImage.onerror = null;
			}
		};
	});

	function loadImage(index: number) {
		if (disposed || index < 0 || index >= images.length) return;

		const isFirstLoad = !hasLoadedImage;
		hasRequestedImage = true;
		selectedImageIndex = index;
		loadedImage = null;
		isImageLoading = true;
		imageError = null;
		isDragging = false;
		ctx?.clearRect(0, 0, canvasSize, canvasSize);

		const img = new Image();
		// A newer selection owns the next load; old callbacks must not overwrite it.
		if (pendingImage) {
			pendingImage.onload = null;
			pendingImage.onerror = null;
		}
		if (renderFrame !== undefined) cancelAnimationFrame(renderFrame);
		pendingImage = img;
		img.onload = () => {
			if (disposed || pendingImage !== img) return;
			loadedImage = img;
			hasLoadedImage = true;
			isImageLoading = false;

			// Calculate minScale first (needed for both paths)
			const cropSize = CROP_SIZE;
			minScale = cropSize / img.width;

			// Apply initial transform if available and this is the first load
			if (isFirstLoad && initialTransform && index === initialTransform.sourceImageIndex) {
				scale = initialTransform.scale;
				rotation = initialTransform.rotation;
				offsetX = initialTransform.offsetX;
				offsetY = initialTransform.offsetY;
			} else {
				// Reset to default using shared function
				scale = minScale;
				rotation = 0;
				offsetX = 0;
				offsetY = 0;
			}

			renderFrame = requestAnimationFrame(() => render());
		};
		img.onerror = () => {
			if (disposed || pendingImage !== img) return;
			isImageLoading = false;
			imageError = 'Unable to load this image. Try again or choose another image.';
		};
		img.src = images[index].dataUrl;
	}

	function resetTransform() {
		if (!loadedImage) return;

		// Calculate minimum scale so image width fits the crop area
		// For portrait images, height extends beyond crop - user can pan vertically
		// For landscape images, this naturally fills the crop area
		const cropSize = CROP_SIZE;
		minScale = cropSize / loadedImage.width;

		// Start at minimum scale (image width matches crop width)
		scale = minScale;
		rotation = 0;
		offsetX = 0;
		offsetY = 0;
		render();
	}

	function render() {
		if (disposed || !ctx || !loadedImage) return;

		const w = canvasSize;
		const h = canvasSize;
		const cropSize = CROP_SIZE;
		const centerX = cropCenterX;
		const centerY = cropCenterY;

		// Clear canvas
		ctx.fillStyle = CANVAS_COLORS.background;
		ctx.fillRect(0, 0, w, h);

		// Save context state
		ctx.save();

		// Transform order for rotation around crop center:
		// 1. Move to crop center
		ctx.translate(centerX, centerY);
		// 2. Rotate around crop center
		ctx.rotate((rotation * Math.PI) / 180);
		// 3. Apply offset (in rotated space)
		ctx.translate(offsetX, offsetY);
		// 4. Scale
		ctx.scale(scale, scale);
		// 5. Draw image centered at this point
		ctx.drawImage(
			loadedImage,
			-loadedImage.width / 2,
			-loadedImage.height / 2,
			loadedImage.width,
			loadedImage.height
		);

		ctx.restore();

		// Draw dark overlay with transparent crop area
		ctx.fillStyle = CANVAS_COLORS.dimOverlay;
		ctx.fillRect(0, 0, w, centerY - cropSize / 2);
		ctx.fillRect(0, centerY + cropSize / 2, w, h - (centerY + cropSize / 2));
		ctx.fillRect(0, centerY - cropSize / 2, centerX - cropSize / 2, cropSize);
		ctx.fillRect(
			centerX + cropSize / 2,
			centerY - cropSize / 2,
			w - (centerX + cropSize / 2),
			cropSize
		);

		// Draw crop border
		ctx.strokeStyle = CANVAS_COLORS.primaryOverlay;
		ctx.lineWidth = 2;
		ctx.strokeRect(centerX - cropSize / 2, centerY - cropSize / 2, cropSize, cropSize);

		// Draw corner handles
		const handleSize = 20;
		ctx.strokeStyle = CANVAS_COLORS.primary;
		ctx.lineWidth = 3;

		// Top-left
		ctx.beginPath();
		ctx.moveTo(centerX - cropSize / 2, centerY - cropSize / 2 + handleSize);
		ctx.lineTo(centerX - cropSize / 2, centerY - cropSize / 2);
		ctx.lineTo(centerX - cropSize / 2 + handleSize, centerY - cropSize / 2);
		ctx.stroke();

		// Top-right
		ctx.beginPath();
		ctx.moveTo(centerX + cropSize / 2 - handleSize, centerY - cropSize / 2);
		ctx.lineTo(centerX + cropSize / 2, centerY - cropSize / 2);
		ctx.lineTo(centerX + cropSize / 2, centerY - cropSize / 2 + handleSize);
		ctx.stroke();

		// Bottom-left
		ctx.beginPath();
		ctx.moveTo(centerX - cropSize / 2, centerY + cropSize / 2 - handleSize);
		ctx.lineTo(centerX - cropSize / 2, centerY + cropSize / 2);
		ctx.lineTo(centerX - cropSize / 2 + handleSize, centerY + cropSize / 2);
		ctx.stroke();

		// Bottom-right
		ctx.beginPath();
		ctx.moveTo(centerX + cropSize / 2 - handleSize, centerY + cropSize / 2);
		ctx.lineTo(centerX + cropSize / 2, centerY + cropSize / 2);
		ctx.lineTo(centerX + cropSize / 2, centerY + cropSize / 2 - handleSize);
		ctx.stroke();
	}

	// Mouse drag for panning
	function handleMouseDown(e: MouseEvent) {
		isDragging = true;
		lastX = e.clientX;
		lastY = e.clientY;
	}

	function handleMouseMove(e: MouseEvent) {
		if (!isDragging) return;

		const dx = e.clientX - lastX;
		const dy = e.clientY - lastY;

		// Convert screen delta to rotated space
		const { rdx, rdy } = screenToRotatedSpace(dx, dy);
		offsetX += rdx;
		offsetY += rdy;

		lastX = e.clientX;
		lastY = e.clientY;
		render();
	}

	function handleMouseUp() {
		isDragging = false;
	}

	// Mouse wheel for zoom (keep for convenience)
	function handleWheel(e: WheelEvent) {
		e.preventDefault();
		const delta = e.deltaY > 0 ? 0.95 : 1.05;
		scale = Math.max(minScale, Math.min(MAX_SCALE, scale * delta));
		render();
	}

	// Touch events
	function handleTouchStart(e: TouchEvent) {
		e.preventDefault();

		if (e.touches.length === 1) {
			isDragging = true;
			lastX = e.touches[0].clientX;
			lastY = e.touches[0].clientY;
		} else if (e.touches.length === 2) {
			isDragging = false;
			lastTouchDistance = getTouchDistance(e.touches);
			lastTouchAngle = getTouchAngle(e.touches);
		}
	}

	function handleTouchMove(e: TouchEvent) {
		e.preventDefault();

		if (e.touches.length === 1 && isDragging) {
			const dx = e.touches[0].clientX - lastX;
			const dy = e.touches[0].clientY - lastY;

			// Convert to rotated space using shared helper
			const { rdx, rdy } = screenToRotatedSpace(dx, dy);
			offsetX += rdx;
			offsetY += rdy;

			lastX = e.touches[0].clientX;
			lastY = e.touches[0].clientY;
		} else if (e.touches.length === 2) {
			// Pinch zoom
			const newDistance = getTouchDistance(e.touches);
			const scaleChange = newDistance / lastTouchDistance;
			scale = Math.max(minScale, Math.min(MAX_SCALE, scale * scaleChange));
			lastTouchDistance = newDistance;

			// Two-finger rotation
			const newAngle = getTouchAngle(e.touches);
			const angleDelta = (newAngle - lastTouchAngle) * (180 / Math.PI);
			rotation = Math.max(MIN_ROTATION, Math.min(MAX_ROTATION, rotation + angleDelta));
			lastTouchAngle = newAngle;
		}

		render();
	}

	function handleTouchEnd(e: TouchEvent) {
		if (e.touches.length === 0) {
			isDragging = false;
		} else if (e.touches.length === 1) {
			isDragging = true;
			lastX = e.touches[0].clientX;
			lastY = e.touches[0].clientY;
		}
	}

	function getTouchDistance(touches: TouchList): number {
		const dx = touches[0].clientX - touches[1].clientX;
		const dy = touches[0].clientY - touches[1].clientY;
		return Math.sqrt(dx * dx + dy * dy);
	}

	function getTouchAngle(touches: TouchList): number {
		const dx = touches[1].clientX - touches[0].clientX;
		const dy = touches[1].clientY - touches[0].clientY;
		return Math.atan2(dy, dx);
	}

	// Slider handlers
	function handleZoomSlider(e: Event) {
		const input = e.target as HTMLInputElement;
		// Convert linear slider position to logarithmic scale
		scale = sliderToScale(parseFloat(input.value));
		render();
	}

	function handleRotationSlider(e: Event) {
		const input = e.target as HTMLInputElement;
		rotation = parseFloat(input.value);
		render();
	}

	// Quick rotation buttons
	function rotateLeft90() {
		rotation = Math.max(MIN_ROTATION, rotation - 90);
		render();
	}

	function rotateRight90() {
		rotation = Math.min(MAX_ROTATION, rotation + 90);
		render();
	}

	// Save cropped image
	function saveCrop() {
		if (disposed || isImageLoading || !loadedImage) return;

		const outputSize = 400;
		const outputCanvas = document.createElement('canvas');
		outputCanvas.width = outputSize;
		outputCanvas.height = outputSize;
		const outputCtx = outputCanvas.getContext('2d');

		if (!outputCtx) return;

		const cropSize = CROP_SIZE;
		const outputScale = outputSize / cropSize;

		outputCtx.fillStyle = CANVAS_COLORS.background;
		outputCtx.fillRect(0, 0, outputSize, outputSize);

		// Same transform order as render, but scaled for output
		outputCtx.translate(outputSize / 2, outputSize / 2);
		outputCtx.rotate((rotation * Math.PI) / 180);
		outputCtx.translate(offsetX * outputScale, offsetY * outputScale);
		outputCtx.scale(scale * outputScale, scale * outputScale);

		outputCtx.drawImage(
			loadedImage,
			-loadedImage.width / 2,
			-loadedImage.height / 2,
			loadedImage.width,
			loadedImage.height
		);

		const dataUrl = outputCanvas.toDataURL('image/jpeg', 0.9);

		// Build transform state so it can be restored later
		const transform: ThumbnailTransform = {
			scale,
			rotation,
			offsetX,
			offsetY,
			sourceImageIndex: selectedImageIndex,
			dataUrl,
		};

		onSave(dataUrl, selectedImageIndex, transform);
	}
</script>

<dialog
	{@attach fromAction(modalDialog)}
	aria-label="Edit Thumbnail"
	oncancel={(event) => {
		event.preventDefault();
		onClose();
	}}
	class="fixed inset-0 z-modal m-0 flex size-full max-h-none max-w-none items-start justify-center overflow-y-auto bg-neutral-950/80 p-4 backdrop:bg-transparent sm:p-8"
>
	<div
		class="my-auto w-full max-w-lg rounded-2xl border border-neutral-700 bg-neutral-900 shadow-xl sm:my-8"
	>
		<div class="flex items-center justify-between border-b border-neutral-700 p-4">
			<div>
				<h3 class="text-body-lg font-semibold text-neutral-100">Edit Thumbnail</h3>
				<p class="max-w-xs truncate text-body-sm text-neutral-400">
					{itemName}
				</p>
			</div>
			<button
				type="button"
				class="flex min-h-touch min-w-touch items-center justify-center rounded-lg p-2 text-neutral-400 transition-colors hover:bg-neutral-700 hover:text-neutral-100"
				onclick={onClose}
				aria-label="Close"
			>
				<X size={20} strokeWidth={1.5} />
			</button>
		</div>

		<!-- Instructions at top for better discovery -->
		<div class="border-b border-neutral-700/50 bg-neutral-800/50 px-4 py-2">
			<p class="text-center text-caption text-neutral-400">
				Drag to pan • Scroll to zoom • On mobile: pinch to zoom, two fingers to rotate
			</p>
		</div>

		<!-- Image selector with larger thumbnails and labels -->
		{#if images.length > 1}
			<div class="border-b border-neutral-700/50 px-4 py-3">
				<span class="mb-2 block text-caption font-medium text-neutral-400">
					Select source image:
				</span>
				<div class="flex gap-3 overflow-x-auto pb-2">
					{#each images as img, index (`${img.file.name}-${img.file.size}-${index}`)}
						<button
							type="button"
							class="flex shrink-0 flex-col items-center gap-1"
							onclick={() => loadImage(index)}
						>
							<div
								class="size-16 overflow-hidden rounded-lg border-2 transition-all {selectedImageIndex ===
								index
									? 'border-primary-500 ring-2 ring-primary-500/30'
									: 'border-neutral-700 hover:border-neutral-600'}"
							>
								<img src={img.dataUrl} alt="Image {index + 1}" class="size-full object-cover" />
							</div>
							<span
								class="text-caption {selectedImageIndex === index
									? 'font-medium text-primary-400'
									: 'text-neutral-500'}"
							>
								Image {index + 1}
							</span>
						</button>
					{/each}
				</div>
			</div>
		{/if}

		<!-- Canvas area with cursor states -->
		{#if isImageLoading}
			<p class="px-4 pt-4 text-center text-body-sm text-neutral-400" role="status">
				Loading image...
			</p>
		{:else if imageError}
			<div class="space-y-2 px-4 pt-4 text-center">
				<p class="text-body-sm text-error-400" role="alert">{imageError}</p>
				<Button variant="secondary" onclick={() => loadImage(selectedImageIndex)}>
					Retry image
				</Button>
			</div>
		{/if}
		<div class="flex touch-none items-center justify-center p-4">
			<canvas
				bind:this={canvas}
				width={canvasSize}
				height={canvasSize}
				class="h-auto max-w-full rounded-lg {isDragging ? 'cursor-grabbing' : 'cursor-grab'}"
				onmousedown={handleMouseDown}
				onmousemove={handleMouseMove}
				onmouseup={handleMouseUp}
				onmouseleave={handleMouseUp}
				onwheel={handleWheel}
				ontouchstart={handleTouchStart}
				ontouchmove={handleTouchMove}
				ontouchend={handleTouchEnd}
			></canvas>
		</div>

		<!-- Slider Controls -->
		<div class="space-y-5 border-t border-neutral-700/50 p-4">
			<!-- Zoom slider with tick marks -->
			<div>
				<div class="mb-2 flex items-center justify-between">
					<label
						for="zoomSlider"
						class="flex items-center gap-1.5 text-caption font-medium text-neutral-300"
					>
						<Search class="text-primary-400" size={16} strokeWidth={1.5} />
						Zoom
					</label>
				</div>
				<!-- Tick marks for zoom -->
				<div class="relative mb-1">
					<div class="flex justify-between px-0.5 text-xxs text-neutral-600">
						<span>Min</span>
						<span>Mid</span>
						<span>Max</span>
					</div>
				</div>
				<input
					id="zoomSlider"
					type="range"
					min="0"
					max="1"
					step="0.005"
					value={zoomSliderValue}
					oninput={handleZoomSlider}
					disabled={!loadedImage}
					class="slider-primary h-2 w-full cursor-pointer rounded-lg bg-neutral-800"
				/>
			</div>

			<!-- Rotation slider with tick marks -->
			<div>
				<div class="mb-2 flex items-center justify-between">
					<label
						for="rotationSlider"
						class="flex items-center gap-1.5 text-caption font-medium text-neutral-300"
					>
						<RotateCcw class="text-primary-400" size={16} strokeWidth={1.5} />
						Rotation
					</label>
				</div>
				<!-- Tick marks for rotation -->
				<div class="relative mb-1 px-11">
					<div class="flex justify-between text-xxs text-neutral-600">
						<span>-180°</span>
						<span>-90°</span>
						<span>0°</span>
						<span>90°</span>
						<span>180°</span>
					</div>
				</div>
				<div class="flex items-center gap-2">
					<button
						type="button"
						class="relative z-10 flex min-h-touch min-w-touch shrink-0 items-center justify-center rounded-lg bg-neutral-800 p-2 text-neutral-400 transition-colors hover:bg-neutral-700 hover:text-neutral-100"
						onclick={rotateLeft90}
						disabled={!loadedImage}
						aria-label="Rotate 90° left"
						title="-90°"
					>
						<RotateCcw size={20} strokeWidth={1.5} />
					</button>
					<input
						id="rotationSlider"
						type="range"
						min={MIN_ROTATION}
						max={MAX_ROTATION}
						step="1"
						value={rotation}
						oninput={handleRotationSlider}
						disabled={!loadedImage}
						class="slider-primary relative z-0 h-2 flex-1 cursor-pointer rounded-lg bg-neutral-800"
					/>
					<button
						type="button"
						class="relative z-10 flex min-h-touch min-w-touch shrink-0 items-center justify-center rounded-lg bg-neutral-800 p-2 text-neutral-400 transition-colors hover:bg-neutral-700 hover:text-neutral-100"
						onclick={rotateRight90}
						disabled={!loadedImage}
						aria-label="Rotate 90° right"
						title="+90°"
					>
						<RotateCw size={20} strokeWidth={1.5} />
					</button>
				</div>
			</div>

			<!-- Reset button -->
			<div class="flex justify-center">
				<button
					type="button"
					class="min-h-touch rounded-lg bg-neutral-800 px-4 py-2 text-body-sm text-neutral-400 transition-colors hover:bg-neutral-700 hover:text-neutral-100"
					onclick={resetTransform}
					disabled={!loadedImage}
				>
					Reset to Default
				</button>
			</div>
		</div>

		<!-- Actions -->
		<div class="flex gap-3 border-t border-neutral-700 p-4">
			<Button variant="secondary" onclick={onClose}>Cancel</Button>
			<Button variant="primary" onclick={saveCrop} disabled={isImageLoading || !loadedImage}>
				<Check size={16} strokeWidth={1.5} />
				<span>Save Thumbnail</span>
			</Button>
		</div>
	</div>
</dialog>

<!-- Slider styling now provided by global .slider-primary utility in app.css -->
