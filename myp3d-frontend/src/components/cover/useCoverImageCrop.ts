import { useId, useRef, useState } from 'react';
import type { ChangeEvent } from 'react';
import type { Area, Point } from 'react-easy-crop';
import { errorMessage } from '../../utils/formatters';

const COVER_SIZE = 500;

const loadImage = (src: string) =>
  new Promise<HTMLImageElement>((resolve, reject) => {
    const image = new Image();
    image.onload = () => resolve(image);
    image.onerror = () => reject(new Error('Failed to load selected image'));
    image.src = src;
  });

const getCroppedCoverDataUrl = async (imageSrc: string, cropArea: Area): Promise<string> => {
  const image = await loadImage(imageSrc);
  const canvas = document.createElement('canvas');
  canvas.width = COVER_SIZE;
  canvas.height = COVER_SIZE;
  const ctx = canvas.getContext('2d');

  if (!ctx) {
    throw new Error('Failed to initialize crop canvas');
  }

  ctx.drawImage(
    image,
    cropArea.x,
    cropArea.y,
    cropArea.width,
    cropArea.height,
    0,
    0,
    COVER_SIZE,
    COVER_SIZE,
  );

  return canvas.toDataURL('image/jpeg', 0.92);
};

const fileToDataUrl = (file: Blob) =>
  new Promise<string>((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result));
    reader.onerror = () => reject(new Error('Failed to read selected cover image'));
    reader.readAsDataURL(file);
  });

interface UseCoverImageCropOptions {
  onError: (message: string) => void;
  onClearError?: () => void;
  outputFilename?: string;
  initialCover?: string;
}

export function useCoverImageCrop({
  onError,
  onClearError,
  outputFilename = 'cover.jpg',
  initialCover,
}: UseCoverImageCropOptions) {
  const zoomInputId = useId();
  const [coverImageBase64, setCoverImageBase64] = useState<string | undefined>(initialCover);
  const [coverFile, setCoverFile] = useState<File | null>(null);
  const [cropSource, setCropSource] = useState<string | null>(null);
  const [crop, setCrop] = useState<Point>({ x: 0, y: 0 });
  const [zoom, setZoom] = useState(1);
  const [croppedAreaPixels, setCroppedAreaPixels] = useState<Area | null>(null);
  const [isCropModalOpen, setIsCropModalOpen] = useState(false);
  const [isApplyingCrop, setIsApplyingCrop] = useState(false);
  const latestCoverRequest = useRef(0);

  const applyCover = async (imageSrc: string, cropArea: Area) => {
    const croppedImage = await getCroppedCoverDataUrl(imageSrc, cropArea);
    const blob = await fetch(croppedImage).then((response) => response.blob());

    setCoverImageBase64(croppedImage);
    setCoverFile(new File([blob], outputFilename, { type: 'image/jpeg' }));
    setIsCropModalOpen(false);
    setCropSource(null);
    onClearError?.();
  };

  const handleCoverFileSelect = async (file: File) => {
    if (!file.type.startsWith('image/')) {
      onError('Cover file must be an image');
      return;
    }

    try {
      const dataUrl = await fileToDataUrl(file);
      await loadImage(dataUrl);
      latestCoverRequest.current += 1;
      setCropSource(dataUrl);
      setCrop({ x: 0, y: 0 });
      setZoom(1);
      setCroppedAreaPixels(null);
      setIsCropModalOpen(true);
      onClearError?.();
    } catch (err) {
      onError(errorMessage(err, 'Invalid cover image'));
    }
  };

  const applyCoverFromUrl = async (url: string) => {
    latestCoverRequest.current += 1;
    const request = latestCoverRequest.current;
    try {
      const response = await fetch(url);
      if (!response.ok) throw new Error('Failed to load the cover');
      const blob = await response.blob();
      const dataUrl = await fileToDataUrl(blob);
      if (latestCoverRequest.current !== request) return false;
      setCoverImageBase64(dataUrl);
      setCoverFile(new File([blob], outputFilename, { type: blob.type }));
      setCropSource(null);
      onClearError?.();
      return true;
    } catch (err) {
      if (latestCoverRequest.current === request) onError(errorMessage(err, 'Failed to load the cover'));
      return false;
    }
  };

  const handleApplyCrop = async () => {
    if (!cropSource || !croppedAreaPixels) {
      onError('Please adjust the crop before applying');
      return;
    }

    try {
      setIsApplyingCrop(true);
      await applyCover(cropSource, croppedAreaPixels);
    } catch (err) {
      onError(errorMessage(err, 'Failed to crop image'));
    } finally {
      setIsApplyingCrop(false);
    }
  };

  const handleCancelCrop = () => {
    setIsCropModalOpen(false);
    setCropSource(null);
  };

  const handleRemoveCover = () => {
    latestCoverRequest.current += 1;
    setCoverImageBase64(undefined);
    setCoverFile(null);
    setCropSource(null);
  };

  const resetCoverState = () => {
    handleRemoveCover();
    setCrop({ x: 0, y: 0 });
    setZoom(1);
    setCroppedAreaPixels(null);
    setIsCropModalOpen(false);
  };

  const handleCropComplete = (_: Area, areaPixels: Area) => {
    setCroppedAreaPixels(areaPixels);
  };

  const handleCoverChange = async (e: ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) {
      return;
    }
    await handleCoverFileSelect(file);
    e.target.value = '';
  };

  const cropModalProps = {
    isOpen: isCropModalOpen,
    cropSource,
    crop,
    zoom,
    isApplyingCrop,
    zoomInputId,
    onCropChange: setCrop,
    onZoomChange: setZoom,
    onCropComplete: handleCropComplete,
    onCancel: handleCancelCrop,
    onApply: handleApplyCrop,
  };

  return {
    cropModalProps,
    coverImageBase64,
    coverFile,
    coverPreview: coverImageBase64 ?? null,
    isCropModalOpen,
    handleCoverFileSelect,
    handleCoverChange,
    applyCoverFromUrl,
    handleRemoveCover,
    resetCoverState,
  };
}
