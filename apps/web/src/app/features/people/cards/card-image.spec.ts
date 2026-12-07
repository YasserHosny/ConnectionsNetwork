import { CardPhotoError, MAX_CARD_IMAGE_BYTES, MAX_CARD_THUMB_BYTES, prepareCardPhoto } from './card-image';

async function photo(width: number, height: number, type = 'image/png'): Promise<File> {
  const canvas = new OffscreenCanvas(width, height);
  const ctx = canvas.getContext('2d')!;
  ctx.fillStyle = '#336699';
  ctx.fillRect(0, 0, width, height);
  ctx.fillStyle = '#ffffff';
  ctx.fillRect(width / 4, height / 4, width / 2, height / 2);
  const blob = await canvas.convertToBlob({ type });
  return new File([blob], 'card.png', { type });
}

/** Random pixels: a JPEG of this stays large. */
async function noisyPhoto(width: number, height: number): Promise<File> {
  const canvas = new OffscreenCanvas(width, height);
  const ctx = canvas.getContext('2d')!;
  const data = ctx.createImageData(width, height);
  for (let i = 0; i < data.data.length; i += 4) {
    data.data[i] = Math.random() * 256;
    data.data[i + 1] = Math.random() * 256;
    data.data[i + 2] = Math.random() * 256;
    data.data[i + 3] = 255;
  }
  ctx.putImageData(data, 0, 0);
  return new File([await canvas.convertToBlob({ type: 'image/png' })], 'noise.png', { type: 'image/png' });
}

async function sizeOf(blob: Blob): Promise<{ width: number; height: number }> {
  const bitmap = await createImageBitmap(blob);
  const size = { width: bitmap.width, height: bitmap.height };
  bitmap.close();
  return size;
}

describe('prepareCardPhoto', () => {
  it('brings a 4000x2500 photo down to 1600x1000 with a 320x200 thumbnail', async () => {
    const result = await prepareCardPhoto(await photo(4000, 2500));

    expect(result.full.type).toBe('image/jpeg');
    expect(await sizeOf(result.full)).toEqual({ width: 1600, height: 1000 });
    expect(result.thumb.type).toBe('image/jpeg');
    expect(await sizeOf(result.thumb)).toEqual({ width: 320, height: 200 });
  });

  it('keeps the aspect ratio of a portrait photo', async () => {
    const result = await prepareCardPhoto(await photo(2000, 4000));

    expect(await sizeOf(result.full)).toEqual({ width: 800, height: 1600 });
    expect(await sizeOf(result.thumb)).toEqual({ width: 160, height: 320 });
  });

  it('never upscales a small photo', async () => {
    const result = await prepareCardPhoto(await photo(300, 200));

    expect(await sizeOf(result.full)).toEqual({ width: 300, height: 200 });
    expect(await sizeOf(result.thumb)).toEqual({ width: 300, height: 200 });
  });

  it('gives a data: URL preview of a JPEG', async () => {
    const result = await prepareCardPhoto(await photo(800, 500));

    expect(result.preview.startsWith('data:image/jpeg;base64,')).toBeTrue();
  });

  it('rejects a file the browser cannot decode as unsupported', async () => {
    const heic = new File([new Uint8Array([0, 0, 0, 24, 102, 116, 121, 112, 104, 101, 105, 99])], 'card.heic', {
      type: 'image/heic',
    });

    const error = await prepareCardPhoto(heic).then(
      () => null,
      (e: unknown) => e,
    );

    expect(error).toBeInstanceOf(CardPhotoError);
    expect((error as CardPhotoError).code).toBe('unsupported');
  });

  it('uses the server limits by default', () => {
    expect(MAX_CARD_IMAGE_BYTES).toBe(1_500_000);
    expect(MAX_CARD_THUMB_BYTES).toBe(200_000);
  });

  it('re-encodes smaller until a noisy photo fits the limits', async () => {
    const file = await noisyPhoto(800, 500);
    const unlimited = await prepareCardPhoto(file);
    expect(unlimited.full.size).toBeGreaterThan(100_000);

    const result = await prepareCardPhoto(file, { full: 100_000, thumb: 8_000 });

    expect(result.full.size).toBeLessThanOrEqual(100_000);
    expect(result.thumb.size).toBeLessThanOrEqual(8_000);
    const size = await sizeOf(result.full);
    expect(size.width).toBeLessThan(800);
    expect(size.width / size.height).toBeCloseTo(1.6, 1);
  });

  it('rejects as too_large when no size fits', async () => {
    const error = await prepareCardPhoto(await noisyPhoto(400, 250), { full: 10, thumb: 10 }).then(
      () => null,
      (e: unknown) => e,
    );

    expect(error).toBeInstanceOf(CardPhotoError);
    expect((error as CardPhotoError).code).toBe('too_large');
  });

  it('puts a transparent photo on white, not black', async () => {
    const canvas = new OffscreenCanvas(100, 100);
    canvas.getContext('2d')!.clearRect(0, 0, 100, 100);
    const file = new File([await canvas.convertToBlob({ type: 'image/png' })], 't.png', { type: 'image/png' });

    const { full } = await prepareCardPhoto(file);

    const bitmap = await createImageBitmap(full);
    const probe = new OffscreenCanvas(1, 1).getContext('2d')!;
    probe.drawImage(bitmap, 50, 50, 1, 1, 0, 0, 1, 1);
    const [r, g, b] = probe.getImageData(0, 0, 1, 1).data;
    expect(Math.min(r, g, b)).toBeGreaterThan(240);
  });
});
