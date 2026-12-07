/**
 * @deprecated This module is deprecated and will be removed in a future release.
 * All production code now uses real API calls via `queries.ts` and `mutations.ts`.
 * These mock data helpers are retained only for local development convenience.
 * Do NOT import this module from production code.
 */

import type { Asset, AssetType } from '../types';
import type { AssetMetadata, TechnicalMetadata, AIMetadata, EditableMetadata } from '../types';

/**
 * Create mock permissions based on asset type
 */
function createMockPermissions(isOwner: boolean = true) {
  return {
    canEdit: isOwner,
    canDelete: isOwner,
    canShare: true,
    canDownload: true,
    editableFields: isOwner ? ['title', 'description', 'tags', 'customFields'] : ['tags'],
  };
}

/**
 * Parse duration string to seconds (e.g., "3:24" -> 204)
 */
function parseDuration(durationStr?: string): number | undefined {
  if (!durationStr) return undefined;
  const parts = durationStr.split(':').map(Number);
  if (parts.length === 2) {
    return parts[0] * 60 + parts[1];
  }
  return undefined;
}

/**
 * Parse dimensions string (e.g., "1920x1080" -> { width: 1920, height: 1080 })
 */
function parseDimensions(dimStr?: string): { width: number; height: number } | undefined {
  if (!dimStr) return undefined;
  const [width, height] = dimStr.split('x').map(Number);
  if (width && height) {
    return { width, height };
  }
  return undefined;
}

/**
 * Create base technical metadata
 */
function createBaseTechnicalMetadata(
  filename: string,
  mimeType: string,
  size: number
): TechnicalMetadata {
  return {
    file: {
      filename,
      mimeType,
      size,
      checksum: 'sha256:' + Math.random().toString(36).substring(2, 15),
      uploadedAt: '2024-01-15T10:30:00Z',
    },
    administrative: {
      owner: 'user-123',
      createdBy: 'user-123',
      modifiedBy: 'user-123',
      createdAt: '2024-01-15T10:30:00Z',
      updatedAt: '2024-01-20T14:45:00Z',
    },
  };
}

/**
 * Create mock AI metadata
 */
function createMockAIMetadata(type: AssetType): AIMetadata {
  const baseAI: AIMetadata = {
    status: 'complete',
    summary: 'AI-generated summary of the content.',
    sentiment: 'neutral',
  };

  if (type === 'video' || type === 'audio') {
    return {
      ...baseAI,
      transcript: [
        {
          start: 0,
          end: 5,
          text: 'Welcome to this presentation.',
          speaker: 'Speaker 1',
          confidence: 0.95,
        },
        {
          start: 5,
          end: 12,
          text: 'Today we will discuss important topics.',
          speaker: 'Speaker 1',
          confidence: 0.92,
        },
        {
          start: 12,
          end: 20,
          text: 'Let me start with the first point.',
          speaker: 'Speaker 1',
          confidence: 0.89,
        },
      ],
      objects: [
        { label: 'person', confidence: 0.98, timestamps: [0, 5, 10, 15] },
        { label: 'microphone', confidence: 0.85, timestamps: [0, 10] },
        { label: 'presentation', confidence: 0.78, timestamps: [5, 15] },
      ],
      scenes: [
        {
          start: 0,
          end: 10,
          description: 'Introduction scene with speaker',
          tags: ['intro', 'speaker'],
        },
        {
          start: 10,
          end: 30,
          description: 'Main content presentation',
          tags: ['content', 'slides'],
        },
      ],
    };
  }

  if (type === 'image') {
    return {
      ...baseAI,
      objects: [
        { label: 'landscape', confidence: 0.95, timestamps: [] },
        { label: 'mountain', confidence: 0.88, timestamps: [] },
        { label: 'sky', confidence: 0.92, timestamps: [] },
      ],
    };
  }

  return baseAI;
}

/**
 * Create mock editable metadata
 */
function createMockEditableMetadata(title: string): EditableMetadata {
  return {
    title,
    description: 'This is a sample description for the asset.',
    tags: ['sample', 'demo', 'test'],
    customFields: {
      project: 'Media Lake Demo',
      department: 'Marketing',
    },
  };
}

// Mock Assets — @deprecated: dev-only, do not import in production code

/** @deprecated */
export const mockVideoAsset: Asset = {
  tenantId: 'tenant-001',
  assetId: 'video-001',
  name: 'Product Launch Video.mp4',
  type: 'video',
  mimeType: 'video/mp4',
  url: 'https://storage.googleapis.com/gtv-videos-bucket/sample/BigBuckBunny.mp4',
  thumbnailUrl: 'https://images.unsplash.com/photo-1536240478700-b869070f9279?w=400',
  size: 45_000_000,
  createdAt: '2024-01-15T10:30:00Z',
  updatedAt: '2024-01-20T14:45:00Z',
  createdBy: 'user-123',
  status: 'active',
  permissions: createMockPermissions(true),
  version: '1.0',
  collectionId: 'collection-001',
  collectionName: 'Marketing Campaign',
};

/** @deprecated */
export const mockAudioAsset: Asset = {
  tenantId: 'tenant-001',
  assetId: 'audio-001',
  name: 'Podcast Episode 42.mp3',
  type: 'audio',
  mimeType: 'audio/mpeg',
  url: 'https://upload.wikimedia.org/wikipedia/commons/2/21/Chopin_-_Pair_of_Nocturnes%2C_Op._27_-_No._2_in_D-Flat_Major.ogg',
  thumbnailUrl: 'https://images.unsplash.com/photo-1493225457124-a3eb161ffa5f?w=400',
  size: 8_500_000,
  createdAt: '2024-01-10T08:00:00Z',
  updatedAt: '2024-01-10T08:00:00Z',
  createdBy: 'user-456',
  status: 'active',
  permissions: createMockPermissions(false),
};

/** @deprecated */
export const mockImageAsset: Asset = {
  tenantId: 'tenant-001',
  assetId: 'image-001',
  name: 'Hero Banner.jpg',
  type: 'image',
  mimeType: 'image/jpeg',
  url: 'https://images.unsplash.com/photo-1506905925346-21bda4d32df4?w=1920',
  thumbnailUrl: 'https://images.unsplash.com/photo-1506905925346-21bda4d32df4?w=400',
  size: 2_300_000,
  createdAt: '2024-01-12T15:20:00Z',
  updatedAt: '2024-01-18T09:30:00Z',
  createdBy: 'user-123',
  status: 'active',
  permissions: createMockPermissions(true),
};

/** @deprecated */
export const mock3DAsset: Asset = {
  tenantId: 'tenant-001',
  assetId: '3d-001',
  name: 'Product Model.glb',
  type: '3d',
  mimeType: 'model/gltf-binary',
  url: 'https://raw.githubusercontent.com/KhronosGroup/glTF-Sample-Models/master/2.0/Duck/glTF-Binary/Duck.glb',
  thumbnailUrl: 'https://images.unsplash.com/photo-1558618666-fcd25c85cd64?w=400',
  size: 15_000_000,
  createdAt: '2024-01-08T11:00:00Z',
  updatedAt: '2024-01-08T11:00:00Z',
  createdBy: 'user-789',
  status: 'active',
  permissions: createMockPermissions(false),
};

/** @deprecated */
export const mockPDFAsset: Asset = {
  tenantId: 'tenant-001',
  assetId: 'pdf-001',
  name: 'Annual Report 2024.pdf',
  type: 'pdf',
  mimeType: 'application/pdf',
  url: 'https://www.w3.org/WAI/WCAG21/Techniques/pdf/img/table-word.pdf',
  thumbnailUrl: 'https://images.unsplash.com/photo-1586281380349-632531db7ed4?w=400',
  size: 5_200_000,
  createdAt: '2024-01-05T09:00:00Z',
  updatedAt: '2024-01-05T09:00:00Z',
  createdBy: 'user-123',
  status: 'active',
  permissions: createMockPermissions(true),
};

/** @deprecated */
export const mockCodeAsset: Asset = {
  tenantId: 'tenant-001',
  assetId: 'code-001',
  name: 'config.json',
  type: 'code',
  mimeType: 'application/json',
  url: '/api/assets/code-001/content',
  size: 2_500,
  createdAt: '2024-01-20T16:00:00Z',
  updatedAt: '2024-01-20T16:00:00Z',
  createdBy: 'user-456',
  status: 'active',
  permissions: createMockPermissions(false),
};

/** @deprecated */
export const mockArchiveAsset: Asset = {
  tenantId: 'tenant-001',
  assetId: 'archive-001',
  name: 'Project Files.zip',
  type: 'archive',
  mimeType: 'application/zip',
  url: '/api/assets/archive-001/download',
  size: 125_000_000,
  createdAt: '2024-01-18T14:30:00Z',
  updatedAt: '2024-01-18T14:30:00Z',
  createdBy: 'user-123',
  status: 'active',
  permissions: createMockPermissions(true),
};

/** @deprecated */
export const mockProcessingAsset: Asset = {
  tenantId: 'tenant-001',
  assetId: 'processing-001',
  name: 'New Upload.mp4',
  type: 'video',
  mimeType: 'video/mp4',
  url: '',
  size: 500_000_000,
  createdAt: '2024-01-21T10:00:00Z',
  updatedAt: '2024-01-21T10:00:00Z',
  createdBy: 'user-123',
  status: 'processing',
  permissions: createMockPermissions(true),
};

// Mock Metadata — @deprecated: dev-only

/** @deprecated */
export const mockVideoMetadata: AssetMetadata = {
  technical: {
    ...createBaseTechnicalMetadata('Product Launch Video.mp4', 'video/mp4', 45_000_000),
    media: {
      duration: 180,
      width: 1920,
      height: 1080,
      frameRate: 30,
      codec: 'H.264',
      bitrate: 2_000_000,
      aspectRatio: '16:9',
    },
  },
  ai: createMockAIMetadata('video'),
  editable: createMockEditableMetadata('Product Launch Video'),
};

/** @deprecated */
export const mockAudioMetadata: AssetMetadata = {
  technical: {
    ...createBaseTechnicalMetadata('Podcast Episode 42.mp3', 'audio/mpeg', 8_500_000),
    media: {
      duration: 2520,
      codec: 'MP3',
      bitrate: 320_000,
      sampleRate: 44100,
      channels: 2,
    },
  },
  ai: createMockAIMetadata('audio'),
  editable: createMockEditableMetadata('Podcast Episode 42'),
};

/** @deprecated */
export const mockImageMetadata: AssetMetadata = {
  technical: {
    ...createBaseTechnicalMetadata('Hero Banner.jpg', 'image/jpeg', 2_300_000),
    media: {
      width: 3840,
      height: 2160,
      colorSpace: 'sRGB',
      dpi: 300,
    },
  },
  ai: createMockAIMetadata('image'),
  editable: createMockEditableMetadata('Hero Banner'),
};

/** @deprecated */
export const mockPDFMetadata: AssetMetadata = {
  technical: {
    ...createBaseTechnicalMetadata('Annual Report 2024.pdf', 'application/pdf', 5_200_000),
    media: {
      pageCount: 48,
    },
  },
  ai: { status: 'complete', summary: 'Annual financial report for fiscal year 2024.' },
  editable: createMockEditableMetadata('Annual Report 2024'),
};

// Mock Data Map — @deprecated: dev-only

/** @deprecated */
export const mockAssets: Record<string, Asset> = {
  'video-001': mockVideoAsset,
  'audio-001': mockAudioAsset,
  'image-001': mockImageAsset,
  '3d-001': mock3DAsset,
  'pdf-001': mockPDFAsset,
  'code-001': mockCodeAsset,
  'archive-001': mockArchiveAsset,
  'processing-001': mockProcessingAsset,
};

/** @deprecated */
export const mockMetadata: Record<string, AssetMetadata> = {
  'video-001': mockVideoMetadata,
  'audio-001': mockAudioMetadata,
  'image-001': mockImageMetadata,
  'pdf-001': mockPDFMetadata,
};

// Sample Assets from AssetShowcase (asset-001 to asset-023)
// These match the IDs used in the AssetShowcase component

interface SampleAssetData {
  id: string;
  filename: string;
  fileType: string;
  fileSize: string;
  dimensions?: string;
  duration?: string;
  dateCreated: string;
  dateModified: string;
  type: 'image' | 'video' | 'audio';
  thumbnail: string;
  mediaUrl: string;
  description: string;
  tags: string[];
}

const sampleAssetsData: SampleAssetData[] = [
  {
    id: 'asset-001',
    filename: 'summer-vacation-2024.mp4',
    fileType: 'MP4',
    fileSize: '45.2 MB',
    dimensions: '1920x1080',
    duration: '3:24',
    dateCreated: '2024-12-15',
    dateModified: '2024-12-15',
    type: 'video',
    thumbnail: 'https://images.unsplash.com/photo-1492144534655-ae79c964c9d7?w=400&h=300&fit=crop',
    mediaUrl: 'https://storage.googleapis.com/gtv-videos-bucket/sample/BigBuckBunny.mp4',
    description: 'Beautiful summer vacation footage captured in stunning 4K quality',
    tags: ['vacation', 'summer', '4K'],
  },
  {
    id: 'asset-002',
    filename: 'mountain-landscape.jpg',
    fileType: 'JPEG',
    fileSize: '8.7 MB',
    dimensions: '4032x3024',
    dateCreated: '2024-12-10',
    dateModified: '2024-12-10',
    type: 'image',
    thumbnail: 'https://images.unsplash.com/photo-1506905925346-21bda4d32df4?w=400&h=300&fit=crop',
    mediaUrl: 'https://images.unsplash.com/photo-1506905925346-21bda4d32df4?w=800&h=600&fit=crop',
    description: 'Majestic mountain landscape with snow-capped peaks and pristine valleys',
    tags: ['nature', 'landscape', 'mountains'],
  },
  {
    id: 'asset-003',
    filename: 'podcast-episode-42.mp3',
    fileType: 'MP3',
    fileSize: '32.1 MB',
    duration: '45:18',
    dateCreated: '2024-12-08',
    dateModified: '2024-12-08',
    type: 'audio',
    thumbnail: 'https://images.unsplash.com/photo-1590602847861-f357a9332bbc?w=400&h=300&fit=crop',
    mediaUrl: 'https://www.soundhelix.com/examples/mp3/SoundHelix-Song-1.mp3',
    description: 'In-depth tech interview discussing the latest industry trends and innovations',
    tags: ['podcast', 'interview', 'tech'],
  },
  {
    id: 'asset-004',
    filename: 'city-timelapse.mp4',
    fileType: 'MP4',
    fileSize: '67.8 MB',
    dimensions: '3840x2160',
    duration: '2:15',
    dateCreated: '2024-12-14',
    dateModified: '2024-12-14',
    type: 'video',
    thumbnail: 'https://images.unsplash.com/photo-1514565131-fce0801e5785?w=400&h=300&fit=crop',
    mediaUrl: 'https://storage.googleapis.com/gtv-videos-bucket/sample/ForBiggerBlazes.mp4',
    description: 'Mesmerizing 4K timelapse of bustling city life from dawn to dusk',
    tags: ['city', 'timelapse', '4K'],
  },
  {
    id: 'asset-005',
    filename: 'ocean-sunset.jpg',
    fileType: 'JPEG',
    fileSize: '12.3 MB',
    dimensions: '5472x3648',
    dateCreated: '2024-12-12',
    dateModified: '2024-12-12',
    type: 'image',
    thumbnail: 'https://images.unsplash.com/photo-1507525428034-b723cf961d3e?w=400&h=300&fit=crop',
    mediaUrl: 'https://images.unsplash.com/photo-1507525428034-b723cf961d3e?w=800&h=600&fit=crop',
    description: 'Breathtaking ocean sunset with golden hour lighting and gentle waves',
    tags: ['ocean', 'sunset', 'beach'],
  },
  {
    id: 'asset-006',
    filename: 'jazz-session.mp3',
    fileType: 'MP3',
    fileSize: '28.5 MB',
    duration: '38:42',
    dateCreated: '2024-12-09',
    dateModified: '2024-12-09',
    type: 'audio',
    thumbnail: 'https://images.unsplash.com/photo-1511379938547-c1f69419868d?w=400&h=300&fit=crop',
    mediaUrl: 'https://www.soundhelix.com/examples/mp3/SoundHelix-Song-2.mp3',
    description: 'Live jazz performance featuring smooth improvisations and soulful melodies',
    tags: ['jazz', 'music', 'live'],
  },
  {
    id: 'asset-007',
    filename: 'wildlife-documentary.mp4',
    fileType: 'MP4',
    fileSize: '89.4 MB',
    dimensions: '1920x1080',
    duration: '5:47',
    dateCreated: '2024-12-11',
    dateModified: '2024-12-11',
    type: 'video',
    thumbnail: 'https://images.unsplash.com/photo-1564760055775-d63b17a55c44?w=400&h=300&fit=crop',
    mediaUrl: 'https://storage.googleapis.com/gtv-videos-bucket/sample/ElephantsDream.mp4',
    description: 'Captivating wildlife documentary showcasing animals in their natural habitat',
    tags: ['wildlife', 'nature', 'documentary'],
  },
  {
    id: 'asset-008',
    filename: 'forest-path.jpg',
    fileType: 'JPEG',
    fileSize: '9.2 MB',
    dimensions: '4608x3072',
    dateCreated: '2024-12-13',
    dateModified: '2024-12-13',
    type: 'image',
    thumbnail: 'https://images.unsplash.com/photo-1441974231531-c6227db76b6e?w=400&h=300&fit=crop',
    mediaUrl: 'https://images.unsplash.com/photo-1441974231531-c6227db76b6e?w=800&h=600&fit=crop',
    description: 'Serene forest path winding through ancient trees and dappled sunlight',
    tags: ['forest', 'nature', 'hiking'],
  },
  {
    id: 'asset-009',
    filename: 'ambient-soundscape.mp3',
    fileType: 'MP3',
    fileSize: '41.7 MB',
    duration: '52:30',
    dateCreated: '2024-12-07',
    dateModified: '2024-12-07',
    type: 'audio',
    thumbnail: 'https://images.unsplash.com/photo-1470225620780-dba8ba36b745?w=400&h=300&fit=crop',
    mediaUrl: 'https://www.soundhelix.com/examples/mp3/SoundHelix-Song-3.mp3',
    description: 'Peaceful ambient soundscape perfect for relaxation and meditation',
    tags: ['ambient', 'relaxation', 'meditation'],
  },
  {
    id: 'asset-010',
    filename: 'urban-architecture.jpg',
    fileType: 'JPEG',
    fileSize: '11.5 MB',
    dimensions: '6000x4000',
    dateCreated: '2024-12-06',
    dateModified: '2024-12-06',
    type: 'image',
    thumbnail: 'https://images.unsplash.com/photo-1480714378408-67cf0d13bc1b?w=400&h=300&fit=crop',
    mediaUrl: 'https://images.unsplash.com/photo-1480714378408-67cf0d13bc1b?w=800&h=600&fit=crop',
    description: 'Modern urban architecture featuring sleek lines and innovative design',
    tags: ['architecture', 'urban', 'modern'],
  },
  {
    id: 'asset-011',
    filename: 'cooking-tutorial.mp4',
    fileType: 'MP4',
    fileSize: '54.3 MB',
    dimensions: '1920x1080',
    duration: '4:12',
    dateCreated: '2024-12-05',
    dateModified: '2024-12-05',
    type: 'video',
    thumbnail: 'https://images.unsplash.com/photo-1556910103-1c02745aae4d?w=400&h=300&fit=crop',
    mediaUrl: 'https://storage.googleapis.com/gtv-videos-bucket/sample/ForBiggerEscapes.mp4',
    description: 'Step-by-step cooking tutorial for creating delicious gourmet meals',
    tags: ['cooking', 'tutorial', 'food'],
  },
  {
    id: 'asset-012',
    filename: 'desert-dunes.jpg',
    fileType: 'JPEG',
    fileSize: '10.1 MB',
    dimensions: '5184x3456',
    dateCreated: '2024-12-04',
    dateModified: '2024-12-04',
    type: 'image',
    thumbnail: 'https://images.unsplash.com/photo-1509316785289-025f5b846b35?w=400&h=300&fit=crop',
    mediaUrl: 'https://images.unsplash.com/photo-1509316785289-025f5b846b35?w=800&h=600&fit=crop',
    description: 'Vast desert landscape with rolling sand dunes under endless blue sky',
    tags: ['desert', 'landscape', 'sand'],
  },
  {
    id: 'asset-013',
    filename: 'tech-review-vlog.mp4',
    fileType: 'MP4',
    fileSize: '72.6 MB',
    dimensions: '2560x1440',
    duration: '6:33',
    dateCreated: '2024-12-03',
    dateModified: '2024-12-03',
    type: 'video',
    thumbnail: 'https://images.unsplash.com/photo-1519389950473-47ba0277781c?w=400&h=300&fit=crop',
    mediaUrl: 'https://storage.googleapis.com/gtv-videos-bucket/sample/ForBiggerFun.mp4',
    description: 'Comprehensive tech review covering the latest gadgets and innovations',
    tags: ['tech', 'review', 'gadgets'],
  },
  {
    id: 'asset-014',
    filename: 'northern-lights.jpg',
    fileType: 'JPEG',
    fileSize: '14.8 MB',
    dimensions: '7360x4912',
    dateCreated: '2024-12-02',
    dateModified: '2024-12-02',
    type: 'image',
    thumbnail: 'https://images.unsplash.com/photo-1579033461380-adb47c3eb938?w=400&h=300&fit=crop',
    mediaUrl: 'https://images.unsplash.com/photo-1579033461380-adb47c3eb938?w=800&h=600&fit=crop',
    description: 'Spectacular aurora borealis dancing across the Arctic night sky',
    tags: ['aurora', 'night', 'nature'],
  },
  {
    id: 'asset-015',
    filename: 'classical-concert.mp3',
    fileType: 'MP3',
    fileSize: '36.9 MB',
    duration: '48:15',
    dateCreated: '2024-12-01',
    dateModified: '2024-12-01',
    type: 'audio',
    thumbnail: 'https://images.unsplash.com/photo-1465847899084-d164df4dedc6?w=400&h=300&fit=crop',
    mediaUrl: 'https://www.soundhelix.com/examples/mp3/SoundHelix-Song-4.mp3',
    description: 'Live orchestral performance of timeless classical masterpieces',
    tags: ['classical', 'orchestra', 'concert'],
  },
  {
    id: 'asset-016',
    filename: 'street-photography.jpg',
    fileType: 'JPEG',
    fileSize: '7.4 MB',
    dimensions: '4000x6000',
    dateCreated: '2024-11-30',
    dateModified: '2024-11-30',
    type: 'image',
    thumbnail: 'https://images.unsplash.com/photo-1449824913935-59a10b8d2000?w=400&h=300&fit=crop',
    mediaUrl: 'https://images.unsplash.com/photo-1449824913935-59a10b8d2000?w=800&h=600&fit=crop',
    description: 'Candid street photography capturing authentic urban moments and life',
    tags: ['street', 'urban', 'photography'],
  },
  {
    id: 'asset-017',
    filename: 'drone-footage.mp4',
    fileType: 'MP4',
    fileSize: '95.2 MB',
    dimensions: '3840x2160',
    duration: '4:58',
    dateCreated: '2024-11-29',
    dateModified: '2024-11-29',
    type: 'video',
    thumbnail: 'https://images.unsplash.com/photo-1473496169904-658ba7c44d8a?w=400&h=300&fit=crop',
    mediaUrl: 'https://storage.googleapis.com/gtv-videos-bucket/sample/ForBiggerJoyrides.mp4',
    description: 'Stunning aerial drone footage showcasing landscapes from above in 4K',
    tags: ['drone', 'aerial', '4K'],
  },
  {
    id: 'asset-018',
    filename: 'waterfall-cascade.jpg',
    fileType: 'JPEG',
    fileSize: '13.1 MB',
    dimensions: '5760x3840',
    dateCreated: '2024-11-28',
    dateModified: '2024-11-28',
    type: 'image',
    thumbnail: 'https://images.unsplash.com/photo-1432405972618-c60b0225b8f9?w=400&h=300&fit=crop',
    mediaUrl: 'https://images.unsplash.com/photo-1432405972618-c60b0225b8f9?w=800&h=600&fit=crop',
    description: 'Powerful waterfall cascading through lush green forest landscape',
    tags: ['waterfall', 'nature', 'water'],
  },
  {
    id: 'asset-019',
    filename: 'electronic-beats.mp3',
    fileType: 'MP3',
    fileSize: '29.3 MB',
    duration: '42:08',
    dateCreated: '2024-11-27',
    dateModified: '2024-11-27',
    type: 'audio',
    thumbnail: 'https://images.unsplash.com/photo-1571330735066-03aaa9429d89?w=400&h=300&fit=crop',
    mediaUrl: 'https://www.soundhelix.com/examples/mp3/SoundHelix-Song-5.mp3',
    description: 'High-energy electronic beats and EDM tracks for your workout',
    tags: ['electronic', 'edm', 'beats'],
  },
  {
    id: 'asset-020',
    filename: 'autumn-colors.jpg',
    fileType: 'JPEG',
    fileSize: '8.9 MB',
    dimensions: '4928x3264',
    dateCreated: '2024-11-26',
    dateModified: '2024-11-26',
    type: 'image',
    thumbnail: 'https://images.unsplash.com/photo-1507003211169-0a1dd7228f2d?w=400&h=300&fit=crop',
    mediaUrl: 'https://images.unsplash.com/photo-1507003211169-0a1dd7228f2d?w=800&h=600&fit=crop',
    description: "Vibrant autumn foliage displaying nature's colorful seasonal transformation",
    tags: ['autumn', 'fall', 'foliage'],
  },
  {
    id: 'asset-021',
    filename: 'sports-highlights.mp4',
    fileType: 'MP4',
    fileSize: '61.7 MB',
    dimensions: '1920x1080',
    duration: '3:45',
    dateCreated: '2024-11-25',
    dateModified: '2024-11-25',
    type: 'video',
    thumbnail: 'https://images.unsplash.com/photo-1461896836934-ffe607ba8211?w=400&h=300&fit=crop',
    mediaUrl: 'https://storage.googleapis.com/gtv-videos-bucket/sample/ForBiggerMeltdowns.mp4',
    description: 'Exciting sports highlights featuring the best action moments',
    tags: ['sports', 'highlights', 'action'],
  },
  {
    id: 'asset-022',
    filename: 'galaxy-stars.jpg',
    fileType: 'JPEG',
    fileSize: '15.6 MB',
    dimensions: '6720x4480',
    dateCreated: '2024-11-24',
    dateModified: '2024-11-24',
    type: 'image',
    thumbnail: 'https://images.unsplash.com/photo-1419242902214-272b3f66ee7a?w=400&h=300&fit=crop',
    mediaUrl: 'https://images.unsplash.com/photo-1419242902214-272b3f66ee7a?w=800&h=600&fit=crop',
    description: 'Stunning deep space photography revealing distant galaxies and stars',
    tags: ['space', 'stars', 'astronomy'],
  },
  {
    id: 'asset-023',
    filename: 'indie-rock-album.mp3',
    fileType: 'MP3',
    fileSize: '34.2 MB',
    duration: '46:52',
    dateCreated: '2024-11-23',
    dateModified: '2024-11-23',
    type: 'audio',
    thumbnail: 'https://images.unsplash.com/photo-1498038432885-c6f3f1b912ee?w=400&h=300&fit=crop',
    mediaUrl: 'https://www.soundhelix.com/examples/mp3/SoundHelix-Song-6.mp3',
    description: 'Alternative indie rock album with raw energy and authentic sound',
    tags: ['indie', 'rock', 'alternative'],
  },
];

/**
 * Convert sample asset data to Asset type
 */
function convertSampleAsset(data: SampleAssetData): Asset {
  const mimeTypes: Record<string, string> = {
    MP4: 'video/mp4',
    JPEG: 'image/jpeg',
    MP3: 'audio/mpeg',
  };

  return {
    tenantId: 'tenant-001',
    assetId: data.id,
    name: data.filename,
    type: data.type,
    mimeType: mimeTypes[data.fileType] || `${data.type}/${data.fileType.toLowerCase()}`,
    url: data.mediaUrl,
    thumbnailUrl: data.thumbnail,
    size: parseFloat(data.fileSize) * 1024 * 1024, // Convert MB to bytes
    createdAt: new Date(data.dateCreated).toISOString(),
    updatedAt: new Date(data.dateModified).toISOString(),
    createdBy: 'user-123',
    status: 'active',
    permissions: createMockPermissions(true),
  };
}

/**
 * Create metadata for sample asset
 */
function createSampleMetadata(data: SampleAssetData): AssetMetadata {
  const mimeTypes: Record<string, string> = {
    MP4: 'video/mp4',
    JPEG: 'image/jpeg',
    MP3: 'audio/mpeg',
  };
  const mimeType = mimeTypes[data.fileType] || `${data.type}/${data.fileType.toLowerCase()}`;
  const size = parseFloat(data.fileSize) * 1024 * 1024;
  const dims = parseDimensions(data.dimensions);
  const duration = parseDuration(data.duration);

  return {
    technical: {
      ...createBaseTechnicalMetadata(data.filename, mimeType, size),
      media: {
        ...(dims && { width: dims.width, height: dims.height }),
        ...(duration && { duration }),
        ...(data.type === 'video' && {
          frameRate: 30,
          codec: 'H.264',
          bitrate: 2_000_000,
          aspectRatio: '16:9',
        }),
        ...(data.type === 'audio' && {
          codec: 'MP3',
          bitrate: 320_000,
          sampleRate: 44100,
          channels: 2,
        }),
        ...(data.type === 'image' && { colorSpace: 'sRGB', dpi: 300 }),
      },
    },
    ai: createMockAIMetadata(data.type),
    editable: {
      title: data.filename.replace(/\.[^/.]+$/, '').replace(/-/g, ' '),
      description: data.description,
      tags: data.tags,
      customFields: {
        project: 'Media Lake Demo',
        department: 'Marketing',
      },
    },
  };
}

// Add sample assets to mockAssets
sampleAssetsData.forEach((data) => {
  mockAssets[data.id] = convertSampleAsset(data);
  mockMetadata[data.id] = createSampleMetadata(data);
});

/**
 * Get mock asset by ID
 * @deprecated Use real API via queries.ts instead
 */
export function getMockAsset(id: string): Asset | undefined {
  if (!import.meta.env.DEV) return undefined;
  return mockAssets[id];
}

/**
 * Get mock metadata by asset ID
 * @deprecated Use real API via queries.ts instead
 */
export function getMockMetadata(id: string): AssetMetadata | undefined {
  if (!import.meta.env.DEV) return undefined;
  return mockMetadata[id];
}

/**
 * Get all mock assets as array
 * @deprecated Use real API via queries.ts instead
 */
export function getAllMockAssets(): Asset[] {
  if (!import.meta.env.DEV) return [];
  return Object.values(mockAssets);
}
