/** Longest side of the photo that is sent (px); a smaller photo is never enlarged. */
export const CARD_MAX_SIDE = 1600;
/** Longest side of the thumbnail (px). */
export const CARD_THUMB_SIDE = 320;
/** JPEG quality of both, the first try. */
export const CARD_JPEG_QUALITY = 0.85;
/** What the server accepts per picture (bytes). */
export const MAX_CARD_IMAGE_BYTES = 1_500_000;
export const MAX_CARD_THUMB_BYTES = 200_000;

/** Lower qualities tried when the first encode is over the limit, then a smaller picture. */
const FALLBACK_QUALITIES = [0.75, 0.65, 0.55];
const SHRINK = 0.8;
const MIN_SIDE = 160;

/**
 * The photo could not be prepared: `unsupported` is a file the browser cannot decode (e.g. HEIC),
 * `too_large` one that stays over the server's size limit even when shrunk.
 */
export class CardPhotoError extends Error {
  constructor(readonly code: 'unsupported' | 'too_large') {
    super(`Card photo ${code}.`);
    this.name = 'CardPhotoError';
  }
}

export interface PreparedCardPhoto {
  /** JPEG, longest side at most 1600 px: what is uploaded. */
  full: Blob;
  /** JPEG, longest side at most 320 px. */
  thumb: Blob;
  /** `data:` URL of `full`, for showing it (the CSP allows `data:` images only, never blob: URLs). */
  preview: string;
}

/**
 * Decodes a photo, fits it to 1600 px and makes a 320 px thumbnail, both JPEG at quality 0.85.
 * A result over the server's byte limit (a noisy low-light shot) is re-encoded at lower quality,
 * then smaller, until it fits. Rejects with `CardPhotoError('unsupported')` when the file cannot
 * be decoded or re-encoded, `'too_large'` when it cannot be made to fit.
 */
export async function prepareCardPhoto(
  file: File,
  limits: { full: number; thumb: number } = { full: MAX_CARD_IMAGE_BYTES, thumb: MAX_CARD_THUMB_BYTES },
): Promise<PreparedCardPhoto> {
  let bitmap: ImageBitmap;
  try {
    bitmap = await createImageBitmap(file, { imageOrientation: 'from-image' });
  } catch {
    throw new CardPhotoError('unsupported');
  }
  try {
    const full = await encode(bitmap, CARD_MAX_SIDE, limits.full);
    const thumb = await encode(bitmap, CARD_THUMB_SIDE, limits.thumb);
    return { full, thumb, preview: await toDataUrl(full) };
  } catch (error) {
    throw error instanceof CardPhotoError ? error : new CardPhotoError('unsupported');
  } finally {
    bitmap.close();
  }
}

function fit(width: number, height: number, maxSide: number): { width: number; height: number } {
  const scale = Math.min(1, maxSide / Math.max(width, height));
  return { width: Math.max(1, Math.round(width * scale)), height: Math.max(1, Math.round(height * scale)) };
}

async function encode(bitmap: ImageBitmap, maxSide: number, maxBytes: number): Promise<Blob> {
  let side = maxSide;
  for (;;) {
    const { width, height } = fit(bitmap.width, bitmap.height, side);
    const canvas = newCanvas(width, height);
    const ctx = canvas.getContext('2d') as CanvasRenderingContext2D | OffscreenCanvasRenderingContext2D;
    // JPEG has no alpha: a transparent PNG or screenshot would turn black.
    ctx.fillStyle = '#ffffff';
    ctx.fillRect(0, 0, width, height);
    ctx.imageSmoothingEnabled = true;
    ctx.imageSmoothingQuality = 'high';
    ctx.drawImage(bitmap, 0, 0, width, height);
    for (const quality of [CARD_JPEG_QUALITY, ...FALLBACK_QUALITIES]) {
      const blob = await toJpeg(canvas, quality);
      if (blob.size <= maxBytes) return blob;
    }
    side = Math.round(Math.max(width, height) * SHRINK);
    if (side < MIN_SIDE) throw new CardPhotoError('too_large');
  }
}

function newCanvas(width: number, height: number): OffscreenCanvas | HTMLCanvasElement {
  if (typeof OffscreenCanvas !== 'undefined') return new OffscreenCanvas(width, height);
  const canvas = document.createElement('canvas');
  canvas.width = width;
  canvas.height = height;
  return canvas;
}

function toJpeg(canvas: OffscreenCanvas | HTMLCanvasElement, quality: number): Promise<Blob> {
  if ('convertToBlob' in canvas) return canvas.convertToBlob({ type: 'image/jpeg', quality });
  return new Promise<Blob>((resolve, reject) =>
    canvas.toBlob((blob) => (blob ? resolve(blob) : reject(new Error('encode failed'))), 'image/jpeg', quality),
  );
}

/** A blob as a `data:` URL. */
export function toDataUrl(blob: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result as string);
    reader.onerror = () => reject(reader.error ?? new Error('read failed'));
    reader.readAsDataURL(blob);
  });
}
