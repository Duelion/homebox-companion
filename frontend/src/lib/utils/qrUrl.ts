import { ApiError, request } from '$lib/api/client';

type ScanResult = { url: string } | { error: string };

/** Raw labels and Homebox paths are local. Only configured shorteners need a server request. */
export async function resolveQrUrl(rawText: string, signal?: AbortSignal): Promise<ScanResult> {
	const text = rawText.trim();
	if (!/^https?:\/\//i.test(text)) return { url: text };
	try {
		const path = new URL(text).pathname;
		if (/\/(?:location\/[a-f0-9-]+|a\/[^/]+)(?:\/|$)/i.test(path)) return { url: path };
		const result = await request<{ resolved_url: string }>('/qr/resolve', {
			method: 'POST',
			signal,
			body: JSON.stringify({ url: text }),
		});
		return { url: new URL(result.resolved_url).pathname };
	} catch (error) {
		if (
			error instanceof ApiError &&
			error.status === 403 &&
			error.message.includes('HBC_QR_TRUSTED_SHORTENERS')
		)
			return {
				error: 'Short link blocked. Only add services you trust to HBC_QR_TRUSTED_SHORTENERS.',
			};
		if (error instanceof ApiError && error.status === 401)
			return { error: 'Session expired. Please log in again.' };
		return {
			error: 'Could not resolve this link. Check the shortener or scan a direct Homebox label.',
		};
	}
}
