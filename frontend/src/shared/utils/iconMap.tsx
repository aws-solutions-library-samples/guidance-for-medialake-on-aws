/**
 * Dynamic icon mapping utility.
 *
 * Provides a lookup from string icon names to lucide-react components.
 * Used by components that receive icon names from data/config (e.g., workflow nodes, dashboard widgets).
 */
import type { LucideIcon } from 'lucide-react';
import {
  Heart,
  FolderPlus,
  Info,
  Trash2,
  Download,
  CloudDownload,
  Pencil,
  File,
  Link,
  Image,
  PlayCircle,
  Music,
  Play,
  Pause,
  Volume2,
  VolumeX,
  X,
  ChevronLeft,
  ChevronRight,
  ChevronDown,
  ChevronUp,
  ArrowRight,
  RefreshCw,
  Plus,
  CheckCircle,
  ClipboardCheck,
  XCircle,
  TextSelect,
  TriangleAlert,
  Search,
  Filter,
  LayoutGrid,
  ListPlus,
  Timer,
  OctagonX,
  Flame,
  CircleUser,
  Cpu,
  Hash,
  MapPin,
  MapPinned,
  Mic,
  Building2,
  Newspaper,
  Tag,
  User,
  Folder,
  UsersRound,
  Maximize2,
  Copy,
  Settings,
  CircleDot,
  Loader2,
  AlertCircle,
  ArrowLeft,
  PanelLeft,
  PanelLeftClose,
  Brain,
  Database,
  Shuffle,
  GitBranch,
  Zap,
  Plug,
  Wrench,
  Bot,
  PackageX,
  Receipt,
  Rocket,
  Clock,
  Eye,
  Inbox,
  Share,
  FolderMinus,
  MoreVertical,
  Check,
  Signal,
  Sparkles,
  Box,
  Code,
  Columns3,
  Container,
  Workflow,
  History,
  Star,
  Activity,
  Upload,
  VectorSquare,
  DatabaseZap,
  AudioWaveform,
  ClosedCaption,
  DownloadCloud,
  FileInput,
  FileSearch,
  Globe,
  FileText,
  Film,
  GitBranchPlus,
  GitMerge,
  Grid,
  LayersPlus,
  ListFilter,
  Mail,
  Server,
  Webhook,
  UserCheck,
  UserPlus,
  UserSearch,
  ScanFace,
  Tags,
  ExternalLink,
  FileImage,
  Scaling,
  ScanSearch,
  FileCheck,
  FileVideo,
  AudioLines,
  AlignLeft,
  Fingerprint,
  Layers,
  LibraryBig,
  MicVocal,
  Ruler,
  ScanText,
  Share2,
  UserRoundCheck,
  UserRoundSearch,
  CalendarX,
  Shield,
  Clapperboard,
  Drama,
  Popcorn,
  ScrollText,
  Camera,
  CalendarDays,
  Gem,
  Shirt,
  Scissors,
  Theater,
  Lock,
  Unlink,
} from 'lucide-react';

/**
 * Map of icon string identifiers to lucide-react components.
 * Supports both `heroicons:*` and `lucide:*` prefixed names, as well as bare names.
 */
const ICON_MAP: Record<string, LucideIcon> = {
  // heroicons mappings
  'heroicons:heart': Heart,
  'heroicons:heart-solid': Heart,
  'heroicons:folder-plus': FolderPlus,
  'heroicons:folder-minus': FolderMinus,
  'heroicons:information-circle': Info,
  'heroicons:trash': Trash2,
  'heroicons:arrow-down-tray': Download,
  'heroicons:pencil': Pencil,
  'heroicons:document': File,
  'heroicons:link': Link,
  'heroicons:photo': Image,
  'heroicons:play-circle': PlayCircle,
  'heroicons:musical-note': Music,
  'heroicons:play': Play,
  'heroicons:pause': Pause,
  'heroicons:speaker-wave': Volume2,
  'heroicons:speaker-x-mark': VolumeX,
  'heroicons:x-mark': X,
  'heroicons:chevron-left': ChevronLeft,
  'heroicons:chevron-right': ChevronRight,
  'heroicons:chevron-down': ChevronDown,
  'heroicons:chevron-up': ChevronUp,
  'heroicons:arrow-right': ArrowRight,
  'heroicons:arrow-path': RefreshCw,
  'heroicons:plus': Plus,
  'heroicons:check-circle': CheckCircle,
  'heroicons:x-circle': XCircle,
  'heroicons:exclamation-triangle': TriangleAlert,
  'heroicons:magnifying-glass': Search,
  'heroicons:funnel': Filter,
  'heroicons:user-circle': CircleUser,
  'heroicons:cpu-chip': Cpu,
  'heroicons:hashtag': Hash,
  'heroicons:map-pin': MapPin,
  'heroicons:microphone': Mic,
  'heroicons:building-office-2': Building2,
  'heroicons:user': User,
  'heroicons:folder': Folder,
  'heroicons:user-group': UsersRound,
  'heroicons:arrows-pointing-out': Maximize2,
  'heroicons:check': Check,
  'heroicons:clock': Clock,
  'heroicons:eye': Eye,
  'heroicons:inbox': Inbox,
  'heroicons:share': Share,
  'heroicons:ellipsis-vertical': MoreVertical,
  'heroicons:signal': Signal,
  'heroicons:sparkles': Sparkles,
  'heroicons:cube': Box,

  // lucide mappings
  'lucide:play': Play,
  'lucide:pause': Pause,
  'lucide:copy': Copy,
  'lucide:trash-2': Trash2,
  'lucide:settings': Settings,
  'lucide:circle-dot': CircleDot,
  'lucide:loader-2': Loader2,
  'lucide:alert-circle': AlertCircle,
  'lucide:alert-triangle': TriangleAlert,
  'lucide:arrow-left': ArrowLeft,
  'lucide:panel-left': PanelLeft,
  'lucide:panel-left-close': PanelLeftClose,
  'lucide:chevron-down': ChevronDown,
  'lucide:chevron-right': ChevronRight,
  'lucide:brain': Brain,
  'lucide:database': Database,
  'lucide:shuffle': Shuffle,
  'lucide:git-branch': GitBranch,
  'lucide:zap': Zap,
  'lucide:plug': Plug,
  'lucide:wrench': Wrench,
  'lucide:bot': Bot,
  'lucide:package-x': PackageX,
  'lucide:rocket': Rocket,
  'lucide:plus': Plus,
  'lucide:check': Check,
  'lucide:x': X,
  'lucide:history': History,
  'lucide:workflow': Workflow,

  // Bare lucide names (for `lucide:${config.icon}` pattern)
  play: Play,
  pause: Pause,
  copy: Copy,
  settings: Settings,
  'circle-dot': CircleDot,
  'loader-2': Loader2,
  'alert-circle': AlertCircle,
  'alert-triangle': TriangleAlert,
  'arrow-left': ArrowLeft,
  'panel-left': PanelLeft,
  'panel-left-close': PanelLeftClose,
  'chevron-down': ChevronDown,
  'chevron-right': ChevronRight,
  brain: Brain,
  database: Database,
  shuffle: Shuffle,
  'git-branch': GitBranch,
  zap: Zap,
  plug: Plug,
  wrench: Wrench,
  bot: Bot,
  'package-x': PackageX,
  rocket: Rocket,
  plus: Plus,
  check: Check,
  x: X,
  'trash-2': Trash2,
  history: History,
  workflow: Workflow,
  heart: Heart,
  folder: Folder,
  clock: Clock,
  eye: Eye,
  // Pipeline node manifest icons (extensions/nodes/*/node-manifest.json).
  //
  // A manifest's `icon` is looked up verbatim, so a bare name that is absent
  // here silently renders the generic Box fallback — the node still works, it
  // just becomes visually indistinguishable from every other unregistered node
  // in the palette and on the canvas. Every icon declared by a shipped node
  // manifest is registered below; `iconMap.nodeManifests.test.ts` fails if a new
  // manifest lands with an unregistered icon.
  //
  // Several manifest names are NOT lucide icon names (there is no lucide
  // `database-edit`, `image-resize`, `video-transcode`, …). That is fine and is
  // what this map is for: it maps a *manifest's* vocabulary onto the closest
  // real lucide component, exactly as the `heroicons:*` and `cpu-chip` entries
  // above do. Manifests are versioned published artifacts, so mapping here is
  // preferred over rewriting historical manifests.
  link: Link,
  image: Image,
  // Asset-embeddings nodes: generate-embeddings and store-embeddings.
  'vector-square': VectorSquare,
  'database-zap': DatabaseZap,
  // media_processing
  'audio-waveform': AudioWaveform,
  box: Box,
  'closed-caption': ClosedCaption,
  'file-input': FileInput,
  'file-search': FileSearch,
  // web-search: a query against the open web.
  globe: Globe,
  'file-text': FileText,
  grid: Grid,
  // No lucide `image-info` / `image-resize`: metadata extraction reads as an
  // image-file inspection, proxy generation as a resize.
  'image-info': FileImage,
  'image-resize': Scaling,
  // No lucide `video-transcode` / `video-check`: the MediaConvert pair is a
  // submit (produce a video) then a finalize (verify what was produced).
  'video-transcode': FileVideo,
  'video-check': FileCheck,
  // content_analysis — a vision model inspecting an image.
  'image-search': ScanSearch,
  // asset_operations / entities
  'layers-plus': LayersPlus,
  // request-download: a download job for the user who started the run.
  download: Download,
  // retrieve-offline-media: bring offline bytes back from archive storage before the
  // next step reads them.
  'cloud-download': CloudDownload,
  'user-plus': UserPlus,
  'user-search': UserSearch,
  // The face pipeline's planning and detection steps. Lucide's
  // ScanFace is exactly the affordance: a face inside framing brackets, which reads as
  // "looking for a face" rather than as a person. The named-identity steps deliberately
  // use the person icons above instead — the difference between finding a face and
  // knowing whose it is, is the whole shape of this feature.
  'scan-face': ScanFace,
  // analyze-shot-window — reads a whole window of shots with a vision model and answers,
  // per shot, whether it opens a scene. ScanSearch is the same glyph `image-search` uses
  // above, and deliberately so: both are "look at this picture and tell me what is in it".
  // The two spellings are two different manifests' short names, and neither owns the
  // other's, so both entries have to exist or one caller falls back to the generic Box.
  'scan-search': ScanSearch,
  // speaker-identify — the voice-lane sibling of the face steps.
  // `mic` and the `microphone` alias below are the SAME glyph on purpose: this is a node
  // manifest's short name, the other is the seeded widget catalog's, and neither owns the
  // other's spelling. Keep both — dropping either sends one caller back to the Box fallback.
  mic: Mic,
  'git-merge': GitMerge,
  'list-filter': ListFilter,
  // transcribe-window — transcribes a named time range rather than a whole asset, so
  // the affordance is a selected span of text, not a microphone. `mic` above is the
  // voice-IDENTITY lane; using it here would conflate "who is speaking" with
  // "transcribe this slice".
  //
  // This one and the two below are registered because a manifest `icon` is looked up
  // VERBATIM, and an unknown name silently falls back to `Box` — on the canvas that is
  // indistinguishable from a node that declared no icon at all.
  // `iconMap.nodeManifests.test.ts` walks every shipped manifest and fails on exactly
  // that gap; these three were the outstanding ones.
  'text-select': TextSelect,
  // plan-time-windows — splits a timeline into the windows the transcribe step then
  // consumes. Columns3 reads as a span divided into adjacent segments.
  'columns-3': Columns3,
  // pipeline-usage-tracking — records per-run consumption for cost attribution. A
  // receipt is the itemised-charges affordance; the alternatives (chart, database)
  // describe where the data ends up rather than what it records.
  receipt: Receipt,
  // No lucide `database-edit`: both metadata nodes write namespaced metadata,
  // which reads as tags rather than as a raw database edit.
  'database-edit': Tags,
  // flow
  'git-branch-plus': GitBranchPlus,
  mail: Mail,
  // No lucide `external-workflow` / `pipeline-branch`: one leaves Media Lake for
  // a customer-owned state machine, the other starts a child pipeline here.
  'external-workflow': ExternalLink,
  'pipeline-branch': Workflow,
  // trigger
  'download-cloud': DownloadCloud,
  // stage-media-range: a window's media is pulled down from the store and cut — the
  // same `download` icon registered above for request-download.
  server: Server,
  webhook: Webhook,
  // review
  'user-check': UserCheck,
  // third_party_integration
  film: Film,
  // Server widget-catalog icons (seed_dashboard/definitions.json)
  star: Star,
  activity: Activity,
  users: UsersRound,
  upload: Upload,
  'clipboard-check': ClipboardCheck,
  'user-group': UsersRound,
  'user-circle': CircleUser,
  microphone: Mic,
  'building-office-2': Building2,
  hashtag: Hash,
  'map-pin': MapPin,
  user: User,
  // Bare names used by entity-type presentation blocks — the seeded catalog's
  // own `organization`/`topic`/`story` icons, and the templates they became.
  // All three silently rendered the Box fallback before being registered here.
  building: Building2,
  tag: Tag,
  newspaper: Newspaper,
  // The seeded `narrative-location` type (a story place, distinct from a real
  // `location`): a film slate reads as "from the production" rather than as a pin, which
  // is exactly the distinction the type exists to draw. Without this entry it would
  // render the Box fallback with no warning (`useEntityIdentity`'s icon gotcha).
  clapperboard: Clapperboard,
  // The seeded `production-location` type (a real place a production uses, distinct from
  // the general `location` it may sit in): a pin on a base reads as "a place in use", next
  // to the general place's plain `map-pin`.
  'map-pinned': MapPinned,
  // The seeded `character` type (a role in a story, distinct from the `person` who
  // plays it): theatre masks read as "a part someone plays", where `user` would put
  // the role in the same visual bucket as the actor.
  drama: Drama,
  // The four `omc-narrative-package` types. Each is a distinct OMC thing and gets its own
  // glyph, so a feature, a scene as written, a scene as shot and a shoot day stay
  // distinguishable in a mixed list: the work (popcorn — `film` is the episode's), the
  // script page, the camera, the calendar day.
  popcorn: Popcorn,
  'scroll-text': ScrollText,
  camera: Camera,
  'calendar-days': CalendarDays,
  // The tier-2 OMC types (second tier): the story's object (a gem), the story's clothing (a
  // shirt), the costume the department makes (scissors), the built set (a theatre). The
  // production object reuses `box`.
  gem: Gem,
  shirt: Shirt,
  scissors: Scissors,
  theater: Theater,
  'cpu-chip': Cpu,
  inbox: Inbox,
  sparkles: Sparkles,
  signal: Signal,
  cube: Box,
  funnel: Filter,
  filter: Filter, // metadata-trigger's manifest uses lucide's own name
  'magnifying-glass': Search,
  // Map/Reduce companion nodes
  'layout-grid': LayoutGrid,
  'list-plus': ListPlus,
  timer: Timer,
  // fail-execution: a stop sign reads as "the run ends here".
  'octagon-x': OctagonX,
  flame: Flame,
  /*
   * Pipeline node icons. Every name here is one some `node-manifest.json` declares.
   * `iconMap.nodeManifests.test.ts` walks the catalog and fails when a declared icon
   * is unregistered, because the fallback is a generic Box and a palette where
   * thirteen nodes share one glyph is unreadable rather than merely plain.
   *
   * `waveform` is deliberately an ALIAS: lucide ships `AudioWaveform` and no
   * `Waveform`, while the structure manifests say `waveform`. Aliasing here leaves
   * the node artifacts untouched, and it is what this map already does for
   * `alert-triangle` -> `TriangleAlert`.
   */
  'audio-lines': AudioLines,
  /*
   * `align-left` is the word-alignment pair (`align-words`, `align-words-submit`):
   * lucide's text-alignment glyph, read here as "put these tokens in a row against
   * a fixed axis", which is what CTC forced alignment does to a transcript.
   */
  'align-left': AlignLeft,
  'library-big': LibraryBig,
  'mic-vocal': MicVocal,
  'scan-text': ScanText,
  'share-2': Share2,
  'user-round-check': UserRoundCheck,
  // resolve-person-portrait — searches an external authority for a picture OF a
  // person. UserRoundSearch reads as "look this person up", which is what the node
  // does; `scan-face` above is the face-DETECTION lane and using it here would
  // conflate recognising a face in footage with identifying a named individual.
  'user-round-search': UserRoundSearch,
  // link-speakers-by-voiceprint — matches window-local speaker labels across a recording by
  // voice embedding. A voiceprint is an identifier, not a voice, so this is not `mic` (the
  // speaker-identify lane against a named roster).
  fingerprint: Fingerprint,
  layers: Layers,
  ruler: Ruler,
  waveform: AudioWaveform,
  /*
   * The polyglot reference nodes (`echo-*`), which exist to demonstrate one
   * runtime/execution tier each rather than to do media work. Both names are
   * direct lucide matches, so these are plain registrations and not aliases like
   * `image-resize` above.
   *
   * `code` is the three Lambda-tier middleware references — echo-rs (Rust ZIP),
   * echo-full-rs (Rust, full decorator) and echo-java (java21). Lucide's `Code`
   * is `</>`, which reads as "sample implementation" and keeps them visually a
   * set, which is what they are.
   *
   * `container` is echo-ecs-rs alone: the only shipped node with
   * `execution_pattern: ecs_fargate`, running hours-long work as a Fargate task
   * instead of inside the 15-minute Lambda ceiling. That tier distinction is the
   * entire point of the node, so it deliberately does NOT share the `code` glyph
   * with its Rust siblings. Note `Box` could not be used here even though a
   * container is box-shaped — `Box` is the unregistered-icon fallback, so it
   * would render as though nothing had been registered at all.
   */
  code: Code,
  container: Container,
  // The TAMS live-source nodes (live-source renditions). Both are lucide's own names:
  // `calendar-x` is live-source-availability (the store deleted media up to a time),
  // `refresh-cw` is source-renditions-refresh (the source's renditions are read again).
  'calendar-x': CalendarX,
  'refresh-cw': RefreshCw,
  // guard-partition-output — refuses a placeholder transcript partition before it is
  // analysed, so the node is a guard on the flow, not a check mark on a result.
  shield: Shield,
  // place-asset-hold (a hold locks the asset) and remove-asset-relationship (an edge
  // removed). Both are lucide's own names.
  lock: Lock,
  unlink: Unlink,
};

/**
 * Look up a lucide-react icon component by its string identifier.
 * Returns `undefined` if no match is found.
 */
export function getIconComponent(iconName: string): LucideIcon | undefined {
  return ICON_MAP[iconName];
}

/**
 * Render a dynamic icon from a string identifier.
 * Falls back to a Box icon if the name is not found.
 */
export function DynamicIcon({
  icon,
  className,
  ...props
}: {
  icon: string;
  className?: string;
  [key: string]: unknown;
}) {
  const IconComponent = ICON_MAP[icon] ?? Box;
  return <IconComponent className={className} {...props} />;
}
