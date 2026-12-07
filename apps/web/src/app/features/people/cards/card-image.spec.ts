import { CardPhotoError, prepareCardPhoto } from './card-image';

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
});
