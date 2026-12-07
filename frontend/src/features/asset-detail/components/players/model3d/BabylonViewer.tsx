/**
 * BabylonViewer Component
 *
 * 3D model viewer using Babylon.js with orbit, zoom, and pan controls.
 * Supports glTF, GLB, OBJ, and STL formats.
 *
 * @requirements 7.1, 7.2, 7.3, 7.4, 7.5
 */

import { useRef, useEffect, useState, useCallback } from 'react';
import { clsx } from 'clsx';
import { RotateCcw, Loader2, Lightbulb, LightbulbOff } from 'lucide-react';
import { useI18n } from '@/i18n';
import {
  isSignedMediaSrc,
  whenMediaRetryIsWorthIt,
  whenMediaSessionReady,
} from '@/shared/api/mediaSession';
import type { PlayerProps } from '../../../types/player.types';

/**
 * Marker prefix stamped on studio-scaffolding objects (light-rig planes,
 * backdrops) by the blend-to-glb export script. Object names survive the
 * whole proxy pipeline, so any mesh carrying the marker belongs to the
 * studio rig layer and is hidden by default.
 */
const RIG_MARKER = '__mlrig__';

/**
 * Heuristic fallback for proxies exported before marker tagging existed:
 * a trivially simple mesh whose material glows at (near) full strength is a
 * studio softbox plane, not subject geometry. Genuine emissive parts
 * (headlights, LED strips, neon) sit on dense meshes and are kept.
 */
const RIG_EMISSIVE_PEAK = 0.5;
const RIG_MAX_VERTICES = 1024;

/** Initial/reset camera pose — low 3/4 view slightly above the horizon. */
const DEFAULT_CAMERA_ALPHA = Math.PI / 2;
const DEFAULT_CAMERA_BETA = Math.PI / 2.4;
/** Camera distance as a multiple of the framed subject's max dimension. */
const FRAME_RADIUS_FACTOR = 1.6;

/** Minimal surface of the Babylon material types we probe for emissive. */
interface EmissiveMaterialLike {
  emissiveColor?: { r: number; g: number; b: number };
  emissiveIntensity?: number;
}

interface ToggleableMesh {
  setEnabled: (value: boolean) => void;
}

/**
 * Babylon.js types for the dynamically imported objects.
 * Using explicit any is safer than incorrect type assertions.
 * These types represent the Babylon.js API surface we use.
 */
interface BabylonEngineRef {
  dispose: () => void;
  runRenderLoop: (callback: () => void) => void;
  resize: () => void;
}

interface BabylonSceneRef {
  render: () => void;
  dispose: () => void;
}

interface BabylonCameraRef {
  alpha: number;
  beta: number;
  radius: number;
}

export default function BabylonViewer({ asset, className }: PlayerProps) {
  const { t } = useI18n(['assets']);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const engineRef = useRef<BabylonEngineRef | null>(null);
  const sceneRef = useRef<BabylonSceneRef | null>(null);
  const cameraRef = useRef<BabylonCameraRef | null>(null);
  const rigMeshesRef = useRef<ToggleableMesh[]>([]);
  const [isLoading, setIsLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [loadProgress, setLoadProgress] = useState(0);
  const [hasRig, setHasRig] = useState(false);
  const [rigVisible, setRigVisible] = useState(false);

  // Initialize Babylon.js
  useEffect(() => {
    if (!canvasRef.current) return;

    let mounted = true;

    const initBabylon = async () => {
      try {
        setIsLoading(true);
        setError(null);
        setLoadProgress(0);

        // Dynamic imports for code splitting
        const BABYLON = await import('@babylonjs/core');
        await import('@babylonjs/loaders');

        if (!mounted || !canvasRef.current) return;

        // Create engine
        const engine = new BABYLON.Engine(canvasRef.current, true, {
          preserveDrawingBuffer: true,
          stencil: true,
        });
        // Store reference - the Babylon.js Engine implements our interface
        engineRef.current = engine;

        // Create scene
        const scene = new BABYLON.Scene(engine);
        scene.clearColor = new BABYLON.Color4(0, 0, 0, 0);
        // KHR PBR Neutral tone mapping compresses highlights so bright/white
        // materials (studio scenes, missing linked material fallbacks) don't
        // blow out to flat white.
        scene.imageProcessingConfiguration.toneMappingEnabled = true;
        scene.imageProcessingConfiguration.toneMappingType =
          BABYLON.ImageProcessingConfiguration.TONEMAPPING_KHR_PBR_NEUTRAL;
        // Store reference - the Babylon.js Scene implements our interface
        sceneRef.current = scene;

        // Create camera
        const camera = new BABYLON.ArcRotateCamera(
          'camera',
          DEFAULT_CAMERA_ALPHA,
          DEFAULT_CAMERA_BETA,
          10,
          BABYLON.Vector3.Zero(),
          scene
        );
        camera.attachControl(canvasRef.current, true);
        camera.wheelPrecision = 50;
        camera.minZ = 0.1;
        // Store reference - the Babylon.js ArcRotateCamera implements our interface
        cameraRef.current = camera;

        // Create lights
        const hemisphericLight = new BABYLON.HemisphericLight(
          'hemisphericLight',
          new BABYLON.Vector3(0, 1, 0),
          scene
        );
        hemisphericLight.intensity = 0.7;

        const directionalLight = new BABYLON.DirectionalLight(
          'directionalLight',
          new BABYLON.Vector3(-1, -2, -1),
          scene
        );
        directionalLight.intensity = 0.5;

        // Load model
        setLoadProgress(10);

        const importModel = () =>
          BABYLON.SceneLoader.ImportMeshAsync('', '', asset.url, scene, (event) => {
            if (event.lengthComputable) {
              const progress = (event.loaded / event.total) * 80 + 10;
              setLoadProgress(Math.round(progress));
            }
          });

        // Babylon reads the file with XHR, which the media-session healer cannot
        // retry (it re-requests only <img> and <video>). A read that goes out
        // before the CloudFront cookies exist is rejected at the edge with 403,
        // and the viewer stayed on "Failed to load 3D model" (dev nightly,
        // So wait for the mint before the first read, and retry once
        // behind it, as PDFViewer and OsdViewer do.
        const signed = isSignedMediaSrc(asset.url ?? '');
        if (signed) await whenMediaSessionReady();
        if (!mounted) return;

        let result: Awaited<ReturnType<typeof importModel>>;
        try {
          result = await importModel();
        } catch (firstError) {
          // Once: "the cookies were not there yet" can only be true one time, and
          // a second failure is a real one (missing object, wrong tenant).
          if (!signed || !mounted) throw firstError;
          await whenMediaRetryIsWorthIt();
          if (!mounted) return;
          result = await importModel();
        }

        if (!mounted) {
          engine.dispose();
          return;
        }

        setLoadProgress(90);

        // Studio scaffolding layer (light-rig planes, backdrops): meshes
        // marker-tagged by the blend-to-glb export script are hidden by
        // default so they can't blow out the frame; a player control toggles
        // them back on. Legacy proxies without markers get a heuristic pass
        // below (after the core bounds are known).
        const hasRigMarker = (mesh: (typeof result.meshes)[number]): boolean => {
          // Marker can sit on the mesh or an ancestor transform node.
          let node: { name?: string; parent?: unknown } | null = mesh;
          while (node) {
            if (node.name?.includes(RIG_MARKER)) return true;
            node = node.parent as { name?: string; parent?: unknown } | null;
          }
          return false;
        };
        const markerRig = result.meshes.filter(hasRigMarker);
        const markerSet = new Set(markerRig);
        const rigMeshes: ToggleableMesh[] = [...markerRig];

        // Center and scale model
        if (result.meshes.length > 0) {
          // Vertex-count-weighted framing: studio-style scenes often carry a
          // huge, low-poly backdrop (ground plane / cyclorama) around a dense
          // subject. Min/max bounds over ALL meshes frame the backdrop and
          // shrink the subject to a speck, so weight each mesh's bounding box
          // by its vertex count and frame the meshes holding ~99% of the
          // scene's vertex mass.
          type MeshStat = {
            min: InstanceType<typeof BABYLON.Vector3>;
            max: InstanceType<typeof BABYLON.Vector3>;
            vertices: number;
          };
          const stats: MeshStat[] = [];
          let totalVertices = 0;
          const collectStat = (mesh: (typeof result.meshes)[number]) => {
            if (!mesh.getBoundingInfo) return;
            const vertices = mesh.getTotalVertices?.() ?? 0;
            const boundingInfo = mesh.getBoundingInfo();
            stats.push({
              min: boundingInfo.boundingBox.minimumWorld.clone(),
              max: boundingInfo.boundingBox.maximumWorld.clone(),
              vertices,
            });
            totalVertices += vertices;
          };
          result.meshes.forEach((mesh) => {
            // Hidden studio-rig geometry must not influence framing.
            if (markerSet.has(mesh)) return;
            collectStat(mesh);
          });
          // Degenerate fallback: if everything is marker-tagged, frame all
          // meshes rather than nothing.
          if (stats.length === 0) {
            result.meshes.forEach(collectStat);
          }

          // Grow the box from the densest mesh outward until it covers 99% of
          // vertices — sparse outliers (the last <1%) don't affect framing.
          stats.sort((a, b) => b.vertices - a.vertices);
          let min = new BABYLON.Vector3(Infinity, Infinity, Infinity);
          let max = new BABYLON.Vector3(-Infinity, -Infinity, -Infinity);
          let covered = 0;
          for (const stat of stats) {
            min = BABYLON.Vector3.Minimize(min, stat.min);
            max = BABYLON.Vector3.Maximize(max, stat.max);
            covered += stat.vertices;
            if (totalVertices > 0 && covered / totalVertices >= 0.99) break;
          }

          // Heuristic rig pass for proxies exported before marker tagging:
          // strongly emissive, trivially low-poly meshes floating OUTSIDE the
          // subject's core box are studio softboxes/sun cards. Genuine
          // emissive parts (headlights, brake lights, neon strips) sit inside
          // the subject's bounds and are kept.
          const pad = {
            x: (max.x - min.x) * 0.15,
            y: (max.y - min.y) * 0.15,
            z: (max.z - min.z) * 0.15,
          };
          result.meshes.forEach((mesh) => {
            if (markerSet.has(mesh) || !mesh.getBoundingInfo) return;
            const vertices = mesh.getTotalVertices?.() ?? 0;
            if (vertices === 0 || vertices > RIG_MAX_VERTICES) return;
            const material = mesh.material as EmissiveMaterialLike | null;
            const emissive = material?.emissiveColor;
            if (!emissive) return;
            const peak =
              Math.max(emissive.r, emissive.g, emissive.b) * (material?.emissiveIntensity ?? 1);
            if (peak < RIG_EMISSIVE_PEAK) return;
            const c = mesh.getBoundingInfo().boundingBox.centerWorld;
            const inside =
              c.x >= min.x - pad.x &&
              c.x <= max.x + pad.x &&
              c.y >= min.y - pad.y &&
              c.y <= max.y + pad.y &&
              c.z >= min.z - pad.z &&
              c.z <= max.z + pad.z;
            if (!inside) rigMeshes.push(mesh);
          });

          // Center the model on the core bounds
          const center = min.add(max).scale(0.5);
          result.meshes.forEach((mesh) => {
            if (mesh.position) {
              mesh.position.subtractInPlace(center);
            }
          });

          // Adjust camera to fit the core bounds
          const size = max.subtract(min);
          const maxDimension = Math.max(size.x, size.y, size.z);
          camera.radius = maxDimension * FRAME_RADIUS_FACTOR;
          camera.target = BABYLON.Vector3.Zero();
        }

        rigMeshes.forEach((mesh) => mesh.setEnabled(false));
        rigMeshesRef.current = rigMeshes;
        setHasRig(rigMeshes.length > 0);
        setRigVisible(false);

        setLoadProgress(100);

        // Start render loop
        engine.runRenderLoop(() => {
          scene.render();
        });

        setIsLoading(false);
      } catch (err) {
        if (mounted) {
          const errorMessage = err instanceof Error ? err.message : 'Failed to load 3D model';
          setError(errorMessage);
          setIsLoading(false);
        }
      }
    };

    // The resize listener is owned by THIS effect, not by the async init: a
    // cleanup returned from `initBabylon` would only be the resolved value of
    // its promise and React would never call it, leaking one listener (bound to
    // a disposed engine) per model load.
    const handleResize = () => engineRef.current?.resize();
    window.addEventListener('resize', handleResize);

    initBabylon();

    return () => {
      mounted = false;
      window.removeEventListener('resize', handleResize);
      if (engineRef.current) {
        engineRef.current.dispose();
        engineRef.current = null;
      }
      sceneRef.current = null;
      cameraRef.current = null;
      rigMeshesRef.current = [];
    };
  }, [asset.url]);

  // Reset camera view
  const handleResetView = useCallback(() => {
    if (cameraRef.current) {
      cameraRef.current.alpha = DEFAULT_CAMERA_ALPHA;
      cameraRef.current.beta = DEFAULT_CAMERA_BETA;
    }
  }, []);

  // Toggle studio scaffolding (light rig / backdrop) visibility
  const handleToggleRig = useCallback(() => {
    setRigVisible((prev) => {
      const next = !prev;
      rigMeshesRef.current.forEach((mesh) => mesh.setEnabled(next));
      return next;
    });
  }, []);

  const buttonClass = clsx(
    'p-2 rounded-full transition-colors duration-150',
    'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary',
    'hover:bg-overlay-light text-text'
  );

  if (error) {
    return (
      <div
        className={clsx(
          'flex flex-col items-center justify-center h-full p-8',
          'bg-status-error-bg',
          className
        )}
      >
        <p className="text-status-error-text mb-2">{t('PLAYER.FAILED_TO_LOAD_3D')}</p>
        <p className="text-sm text-text-secondary">{error}</p>
      </div>
    );
  }

  return (
    <div
      className={clsx(
        'relative w-full h-full',
        'rounded-b-xl overflow-hidden',
        'bg-gradient-to-br from-surface to-background',
        className
      )}
    >
      {/* Canvas */}
      <canvas
        ref={canvasRef}
        className="w-full h-full outline-none focus-visible:ring-2 focus-visible:ring-primary focus-visible:ring-inset"
        tabIndex={0}
      />

      {/* Loading overlay */}
      {isLoading && (
        <div className="absolute inset-0 flex flex-col items-center justify-center bg-overlay-backdrop">
          <Loader2 className="w-12 h-12 text-overlay-text animate-spin mb-4" />
          <div className="w-48 h-2 bg-overlay-light rounded-full overflow-hidden">
            <div
              className="h-full bg-primary transition-all duration-300"
              style={{ width: `${loadProgress}%` }}
            />
          </div>
          <p className="text-text-secondary text-sm mt-2">
            {t('PLAYER.LOADING_MODEL', { progress: loadProgress })}
          </p>
        </div>
      )}

      {/* Controls */}
      {!isLoading && (
        <div
          className={clsx(
            'absolute bottom-4 left-1/2 -translate-x-1/2',
            'flex items-center gap-2 px-4 py-2 rounded-full',
            'bg-[var(--surface-bg)] surface-backdrop shadow-lg'
          )}
        >
          <button
            type="button"
            onClick={handleResetView}
            className={buttonClass}
            aria-label={t('PLAYER.RESET_VIEW')}
            title={t('PLAYER.RESET_VIEW')}
          >
            <RotateCcw className="w-5 h-5" />
          </button>

          {hasRig && (
            <button
              type="button"
              onClick={handleToggleRig}
              className={buttonClass}
              aria-label={rigVisible ? t('PLAYER.STUDIO_RIG_HIDE') : t('PLAYER.STUDIO_RIG_SHOW')}
              title={rigVisible ? t('PLAYER.STUDIO_RIG_HIDE') : t('PLAYER.STUDIO_RIG_SHOW')}
              aria-pressed={rigVisible}
            >
              {rigVisible ? (
                <Lightbulb className="w-5 h-5" />
              ) : (
                <LightbulbOff className="w-5 h-5" />
              )}
            </button>
          )}

          <span className="text-xs text-text-secondary ml-2">{t('PLAYER.DRAG_ROTATE')}</span>
        </div>
      )}
    </div>
  );
}
