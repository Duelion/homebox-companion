// Homebox and AI responses use unit prices. Keep that contract in saved drafts too.
function units(quantity: number | undefined) {
	return quantity && Number.isInteger(quantity) && quantity > 0 ? quantity : 1;
}

export function purchaseTotal(price: number | null | undefined, quantity: number | undefined) {
	if (price == null || units(quantity) === 1) return price;
	// Suppress binary floating-point noise in the editable total, without rounding to cents.
	return Number((price * units(quantity)).toPrecision(15));
}

export function unitPrice(total: number | null | undefined, quantity: number | undefined) {
	return total == null ? null : total / units(quantity);
}

export function reprice(
	price: number | null | undefined,
	previous: number | undefined,
	next: number | undefined
) {
	return unitPrice(purchaseTotal(price, previous), next);
}
