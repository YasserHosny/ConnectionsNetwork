/** Longest side of the photo that is sent (px); a smaller photo is never enlarged. */
export const CARD_MAX_SIDE = 1600;
/** Longest side of the thumbnail (px). */
export const CARD_THUMB_SIDE = 320;
/** JPEG quality of both. */
export const CARD_JPEG_QUALITY = 0.85;

/** The photo could not be prepared; `unsupported` is a file the browser cannot decode (e.g. HEIC). */
export class CardPhotoError extends Error {
  constructor(readonly code: 'unsupported') {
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
 * Rejects with `CardPhotoError('unsupported')` when the file cannot be decoded or re-encoded.
 */
export async function prepareCardPhoto(file: File): Promise<PreparedCardPhoto> {
  let bitmap: ImageBitmap;
  try {
    bitmap = await createImageBitmap(file, { imageOrientation: 'from-image' });
  } catch {
    throw new CardPhotoError('unsupported');
  }
  try {
    const full = await encode(bitmap, CARD_MAX_SIDE);
    const thumb = await encode(bitmap, CARD_THUMB_SIDE);
    return { full, thumb, preview: await toDataUrl(full) };
  } catch {
    throw new CardPhotoError('unsupported');
  } finally {
    bitmap.close();
  }
}

function fit(width: number, height: number, maxSide: number): { width: number; height: number } {
  const scale = Math.min(1, maxSide / Math.max(width, height));
  return { width: Math.max(1, Math.round(width * scale)), height: Math.max(1, Math.round(height * scale)) };
}

async function encode(bitmap: ImageBitmap, maxSide: number): Promise<Blob> {
  const { width, height } = fit(bitmap.width, bitmap.height, maxSide);
  if (typeof OffscreenCanvas !== 'undefined') {
    const canvas = new OffscreenCanvas(width, height);
    canvas.getContext('2d')!.drawImage(bitmap, 0, 0, width, height);
    return canvas.convertToBlob({ type: 'image/jpeg', quality: CARD_JPEG_QUALITY });
  }
  const canvas = document.createElement('canvas');
  canvas.width = width;
  canvas.height = height;
  canvas.getContext('2d')!.drawImage(bitmap, 0, 0, width, height);
  return new Promise<Blob>((resolve, reject) =>
    canvas.toBlob((blob) => (blob ? resolve(blob) : reject(new Error('encode failed'))), 'image/jpeg', CARD_JPEG_QUALITY),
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
