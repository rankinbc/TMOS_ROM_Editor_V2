// Zustand store for TMOS Randomizer UI state

import { create } from 'zustand';
import type { RandomizationPlan, RandomizerSettings } from '../types/randomizer';
import type { FieldMetadataResponse } from '../types/metadata';
import {
  api,
  type AssetManifest,
  type ChapterData,
  type NavigationUpdateRequest,
  type TileBankEntry,
  type InventoryCapsResponse,
  type InventoryCapPatch,
  type ItemsResponse,
  type ExpTableResponse,
  type ExpUsageResponse,
  type PlayerStatsResponse,
  type PlayerStatsPreview,
  type PlayerStatsPreset,
  type PlayerStatsTransform,
  type BattleEnemy,
  type SelectableEnemy,
  type ChapterLineups,
  type ChapterGroups,
  type EncounterGroupPatch,
  type EnemyStatPatch,
  type ScreenData,
  type ScreenFieldsUpdate,
  type ScreenVanilla,
  type ShopEconomyResponse,
  type AlliesResponse,
  type TroopersResponse,
  type ApplyPreviewResult,
} from '../api/client';

// Enemies-tab sub-sections (also used by the URL router).
export type EnemiesSection =
  | 'roster'
  | 'encounters'
  | 'bosses'
  | 'overworld'
  | 'encrates'
  | 'tbformulas';

// Entity-centric IA: 8 entity tabs (Expert tab retired).
export type TabType = 'world' | 'enemies' | 'items' | 'hero' | 'allies' | 'graphics' | 'randomize' | 'debug';

export interface EditLogEntry {
  ts: number;                     // ms since epoch
  field: string;                  // human-readable: "HP[7]", "Sword index[5]", "Damage value[3]"
  rom_offset: string;             // "$1F73B" or "$1F66C high nibble"
  before: number;
  after: number;
  cascade?: string;               // optional: "affects sword L5-L8, rod L7"
}
export type ModalType = 'settings' | 'load' | 'export' | 'randomize' | null;
export type ViewMode = 'grid' | 'navigation';

// ---------------------------------------------------------------------------
// Undo/redo journal for screen edits.
// Each entry is one user-level edit (possibly touching several screens) with
// the ops needed to restore the BEFORE state (undo) and AFTER state (redo).
// Ops replay through the raw API, then the current chapter is reloaded.
// ---------------------------------------------------------------------------

type JournalOp =
  | { kind: 'fields'; chapter: number; screen: number; fields: ScreenFieldsUpdate }
  | { kind: 'tiles'; chapter: number; screen: number; top_tiles: number; bottom_tiles: number }
  | { kind: 'nav'; chapter: number; screen: number; nav: { right: number; left: number; down: number; up: number } };

export interface EditJournalEntry {
  label: string;
  undo: JournalOp[];
  redo: JournalOp[];
}

const JOURNAL_CAP = 100;
// Suppress journaling while replaying ops (module-level; not UI state).
let journalSuppressed = false;
// When set, wrapped actions append here instead of pushing entries —
// lets composite ops (paste, revert, bulk edit) undo as one step.
let journalGroup: EditJournalEntry | null = null;

function pushJournal(
  set: (fn: (s: RandomizerState) => Partial<RandomizerState>) => void,
  entry: EditJournalEntry
): void {
  if (journalSuppressed) return;
  if (journalGroup) {
    // Group undo ops PREPEND (must restore in reverse order of application).
    journalGroup.undo.unshift(...entry.undo);
    journalGroup.redo.push(...entry.redo);
    return;
  }
  set((s) => ({
    undoStack: [...s.undoStack.slice(-(JOURNAL_CAP - 1)), entry],
    redoStack: [],
  }));
}

async function applyJournalOp(op: JournalOp): Promise<void> {
  if (op.kind === 'fields') {
    await api.updateScreenFields(op.chapter, op.screen, op.fields);
  } else if (op.kind === 'tiles') {
    await api.updateScreenTiles(op.chapter, op.screen, {
      top_tiles: op.top_tiles,
      bottom_tiles: op.bottom_tiles,
    });
  } else {
    // Nav bytes: 0xFF = disconnect (-1 on the wire); 0xFE (building
    // entrance) can't be recreated via this endpoint — skip those.
    const wire = (v: number) => (v === 0xff ? -1 : v === 0xfe ? undefined : v);
    await api.updateScreenNavigation(op.chapter, op.screen, {
      nav_right: wire(op.nav.right),
      nav_left: wire(op.nav.left),
      nav_down: wire(op.nav.down),
      nav_up: wire(op.nav.up),
      bidirectional: false,
    });
  }
}

function navSnapshot(screen: ScreenData) {
  return {
    right: screen.nav_right,
    left: screen.nav_left,
    down: screen.nav_down,
    up: screen.nav_up,
  };
}

// Generic cross-view focus: a link sets this to switch tab AND land on a
// section/item. Destination views consume it once on mount/update.
export interface FocusTarget {
  tab: TabType;
  section?: string;  // destination view's local section/sub-tab id
  kind?: string;     // e.g. 'ally'
  id?: number;       // e.g. a content byte to resolve to an ally
}

// Section map from backend (after apply-preview)
export interface SectionMapData {
  applied: boolean;
  seed?: number;
  chapters: Record<number, {
    screen_count: number;
    section_count: number;
    screens: Record<number, {
      section_id: number;
      local_id: number;
      section_type: string;
      grid_x?: number;
      grid_y?: number;
    }>;
  }>;
}

interface RandomizerState {
  // ROM State
  romLoaded: boolean;
  romFilename: string | null;
  romChecksum: string | null;
  romChapters: { chapter_num: number; screen_count: number }[];

  // Chapter Data (from ROM)
  chapterData: ChapterData | null;
  chapterLoading: boolean;

  // Settings
  settings: RandomizerSettings;

  // Plan
  plan: RandomizationPlan | null;
  planLoading: boolean;
  // Human-readable progress while the async randomize job runs (null when idle).
  planProgress: string | null;

  // Navigability of the last applied plan (warp-aware, vs stock baseline)
  lastNavigability: { ok: boolean; fragmentedChapters: number[] } | null;

  // Full result of the last applied plan (seed summary panel): shop and
  // enemy spoilers, screen count, per-chapter navigability detail.
  lastSeedSummary: ApplyPreviewResult | null;

  // Section Map (from backend after apply-preview)
  sectionMap: SectionMapData | null;

  // UI State
  selectedChapter: number;
  selectedTab: TabType;
  // Enemies-tab navigation (URL-addressable; lifted from component-local state)
  enemiesSection: EnemiesSection;
  enemiesSelectedId: number | null;
  enemiesChapter: number;
  selectedSection: string | null;
  selectedScreen: number | null;
  focusTarget: FocusTarget | null;
  modalOpen: ModalType;
  viewMode: ViewMode;

  // API State
  apiConnected: boolean;
  apiError: string | null;
  assets: AssetManifest | null;

  // Field metadata (safety tiers, descriptions, enums) — loaded once on startup.
  fieldMetadata: FieldMetadataResponse | null;

  // Vanilla (as-uploaded) bytes for the screen being edited, for change comparison.
  screenVanilla: ScreenVanilla | null;

  // Drag-drop state
  draggingScreen: number | null;

  // Tile Bank state
  tileBankData: TileBankEntry[] | null;
  tileBankLoading: boolean;
  selectedTileIndex: number | null;

  // Tile section walkability signatures (lazy, session-cached)
  tileWalkability: Record<string, string> | null;
  tileWalkabilityLoading: boolean;

  // Tile section biome/theme table (lazy, session-cached)
  tileThemes: Record<string, string> | null;
  tileThemesLoading: boolean;

  // Shop economy state (item_code + base_price per slot, trooper cost)
  shopEconomy: ShopEconomyResponse | null;
  shopEconomyLoading: boolean;
  shopEconomyError: string | null;

  // Inventory Caps state (formerly "Shop Table")
  inventoryCaps: InventoryCapsResponse | null;
  inventoryCapsLoading: boolean;
  inventoryCapsError: string | null;

  // Items registry state (static metadata from /api/rom/items)
  items: ItemsResponse | null;
  itemsLoading: boolean;
  itemsError: string | null;

  // Allies roster state (from /api/rom/allies)
  allies: AlliesResponse | null;
  alliesLoading: boolean;
  alliesError: string | null;

  // Troopers state (from /api/rom/troopers)
  troopers: TroopersResponse | null;
  troopersLoading: boolean;
  troopersError: string | null;

  // EXP Table state
  expTable: ExpTableResponse | null;
  expUsage: ExpUsageResponse['usage'] | null;
  expLoading: boolean;
  expError: string | null;

  // Player Stats state
  playerStats: PlayerStatsResponse | null;
  playerStatsLoading: boolean;
  playerStatsError: string | null;
  playerStatsPresets: PlayerStatsPreset[] | null;
  playerStatsPreview: PlayerStatsPreview | null;
  playerStatsPreviewLevel: number;

  // Enemies state
  battleEnemies: BattleEnemy[] | null;
  enemyVanillaStats: Record<string, import('../api/client').EnemyStat> | null;
  encounterLineups: ChapterLineups[] | null;
  encounterLineupsVanilla: ChapterLineups[] | null;
  encounterGroups: ChapterGroups[] | null;
  encounterGroupsVanilla: ChapterGroups[] | null;
  enemiesLoading: boolean;
  enemiesError: string | null;

  // Canonical safe-to-select enemy list (for dropdowns); loaded on API connect.
  selectableEnemies: SelectableEnemy[];

  // Edit log (cross-feature)
  editLog: EditLogEntry[];

  // Actions
  setRomLoaded: (loaded: boolean, filename?: string, checksum?: string, chapters?: { chapter_num: number; screen_count: number }[]) => void;
  setSettings: (settings: Partial<RandomizerSettings>) => void;
  setPlan: (plan: RandomizationPlan | null) => void;
  setPlanLoading: (loading: boolean) => void;
  setSelectedChapter: (chapter: number) => void;
  setSelectedTab: (tab: TabType) => void;
  setEnemiesSection: (section: EnemiesSection) => void;
  setEnemiesSelectedId: (id: number | null) => void;
  setEnemiesChapter: (ch: number) => void;
  setSelectedSection: (section: string | null) => void;
  setSelectedScreen: (screen: number | null) => void;
  setFocusTarget: (target: FocusTarget) => void;
  consumeFocusTarget: () => FocusTarget | null;
  setModalOpen: (modal: ModalType) => void;
  setViewMode: (mode: ViewMode) => void;
  regeneratePlan: () => void;

  // API Actions
  checkApiConnection: () => Promise<void>;
  uploadRom: (file: File) => Promise<void>;
  loadDefaultRom: () => Promise<void>;
  checkRomStatus: () => Promise<void>;
  loadChapterData: (chapterNum: number) => Promise<void>;
  fetchPlanFromApi: (seed?: number) => Promise<void>;
  loadAssetManifest: () => Promise<void>;
  loadSectionMap: () => Promise<void>;
  loadFieldMetadata: () => Promise<void>;
  loadScreenVanilla: (chapterNum: number, screenIndex: number) => Promise<void>;

  // Drag-drop actions
  setDraggingScreen: (screen: number | null) => void;
  updateScreenNavigation: (
    screenIndex: number,
    update: NavigationUpdateRequest
  ) => Promise<void>;
  updateScreenTiles: (
    screenIndex: number,
    update: { top_tiles?: number; bottom_tiles?: number }
  ) => Promise<{ datapointer_changed: boolean; chr_changed: boolean }>;
  updateScreenFields: (
    screenIndex: number,
    fields: ScreenFieldsUpdate
  ) => Promise<void>;

  // Undo/redo journal for screen edits (fields, tiles, nav). Entries hold
  // inverse ops replayed through the raw API; capped at 100.
  undoStack: EditJournalEntry[];
  redoStack: EditJournalEntry[];
  undoEdit: () => Promise<void>;
  redoEdit: () => Promise<void>;

  // Multi-select (Ctrl+click) for bulk field edits; cleared on chapter switch.
  multiSelected: Set<number>;
  toggleMultiSelect: (screenIndex: number) => void;
  clearMultiSelect: () => void;
  bulkUpdateFields: (fields: ScreenFieldsUpdate) => Promise<void>;

  // Screen clipboard (copy/paste editable bytes between screens; survives
  // chapter switches — pasting cross-chapter is allowed and useful)
  screenClipboard: {
    fields: ScreenFieldsUpdate;
    top_tiles: number;
    bottom_tiles: number;
    sourceChapter: number;
    sourceIndex: number;
  } | null;
  copyScreen: (screenIndex: number) => void;
  pasteScreen: (screenIndex: number) => Promise<void>;
  revertScreenToVanilla: (screenIndex: number) => Promise<void>;

  // Tile Bank actions
  loadTileBankData: () => Promise<void>;
  setSelectedTileIndex: (index: number | null) => void;
  loadTileWalkability: () => Promise<void>;
  loadTileThemes: () => Promise<void>;
  updateTileBankTile: (
    index: number,
    minitiles: [number, number, number, number]
  ) => Promise<void>;
  navigateToTile: (index: number) => void;

  // Shop economy actions
  loadShopEconomy: () => Promise<void>;
  updateShopSlot: (shopIndex: number, slotIndex: number, patch: { item_code?: number; base_price?: number }) => Promise<void>;
  updateTrooperCost: (cost: number) => Promise<void>;

  // Inventory caps actions (formerly "shops")
  loadInventoryCaps: () => Promise<void>;
  updateInventoryCap: (slotIndex: number, patch: InventoryCapPatch) => Promise<void>;

  // Items registry action
  loadItems: () => Promise<void>;

  // Allies / Troopers actions
  loadAllies: () => Promise<void>;
  loadTroopers: () => Promise<void>;

  // EXP table actions
  loadExpTable: () => Promise<void>;
  loadExpUsage: () => Promise<void>;
  updateExpEntry: (index: number, value: number) => Promise<void>;

  // Player Stats actions
  loadPlayerStats: () => Promise<void>;
  loadPlayerStatsPresets: () => Promise<void>;
  loadPlayerStatsPreview: (level: number) => Promise<void>;
  setPlayerStatsPreviewLevel: (level: number) => void;
  updatePlayerHp: (level: number, value: number) => Promise<void>;
  updateSwordIndex: (level: number, value: number) => Promise<void>;
  updateRodIndex: (level: number, value: number) => Promise<void>;
  updateDamageValue: (index: number, value: number) => Promise<void>;
  applyPlayerStatsPreset: (name: string) => Promise<void>;
  applyPlayerStatsTransform: (t: PlayerStatsTransform) => Promise<void>;

  // Enemies actions
  loadEnemies: () => Promise<void>;
  loadSelectableEnemies: () => Promise<void>;
  loadEncounterLineups: () => Promise<void>;
  loadEncounterGroups: () => Promise<void>;
  updateLineupSlot: (chapter: number, lineupIdx: number, slot: number, enemyId: number) => Promise<void>;
  updateLineupStartByte: (chapter: number, lineupIdx: number, value: number) => Promise<void>;
  updateEncounterGroup: (chapter: number, entryIndex: number, patch: EncounterGroupPatch) => Promise<void>;
  updateEnemyStat: (enemyId: number, patch: EnemyStatPatch) => Promise<void>;

  // Edit log
  pushEditLog: (entry: EditLogEntry) => void;
  clearEditLog: () => void;

  // Navigation
  jumpToWorldScreen: (chapter: number, screenIndex: number) => Promise<void>;
}

function getDefaultSettings(): RandomizerSettings {
  return {
    strategy: 'cohesive',
    preset: 'standard',
    shuffle_overworld: true,
    shuffle_towns: true,
    shuffle_dungeons: true,
    randomize_mazes: false,
    shop_randomization: {
      enabled: true,
      randomize_items: false,
      randomize_prices: true,
      price_variance: 0.25,
      randomize_magic_prices: false,
    },
    enemy_randomization: {
      enabled: false,
      shuffle_lineups: true,
      reassign_groups: false,
      reward_jitter: false,
    },
    section_planning: {
      overworld_count_weights: { 1: 35, 2: 50, 3: 15 },
      town_count_weights: { 1: 10, 2: 60, 3: 30 },
      dungeon_count_weights: { 1: 85, 2: 15 },
      maze_count_weights: { 0: 5, 1: 70, 2: 25 },
    },
    section_shaping: {
      shape_weights: {
        overworld: { blob: 60, branching: 25, linear: 10, grid: 5 },
        town: { blob: 40, grid: 40, branching: 15, linear: 5 },
        dungeon: { branching: 45, blob: 30, linear: 20, grid: 5 },
        maze: { linear: 40, branching: 35, blob: 20, grid: 5 },
      },
      compactness_variance: 0.15,
    },
    section_connection: {
      topology_weights: { linear: 25, hub: 25, branching: 35, freeform: 15 },
      towns_only_overworld: true,
      dungeon_always_last: true,
    },
    content_placement: {
      encounter_density: 0.3,
      shops_per_town: { min: 1, max: 3 },
      hotels_per_town: { min: 1, max: 2 },
    },
    difficulty: {
      enemy_scaling: 'normal',
      shop_price_multiplier: 1.0,
    },
  };
}

// Detects "No ROM loaded" backend errors and clears romLoaded so the upload
// UI re-appears. Called from each loader's catch.
function _maybeResetRomLoaded(set: (s: Partial<RandomizerState>) => void, error: unknown): string {
  const msg = error instanceof Error ? error.message : 'Unknown error';
  if (msg.toLowerCase().includes('no rom loaded')) {
    set({ romLoaded: false, romFilename: null, romChecksum: null });
  }
  return msg;
}

export const useRandomizerStore = create<RandomizerState>((set, get) => ({
  // Initial state
  romLoaded: false,
  romFilename: null,
  romChecksum: null,
  romChapters: [],
  chapterData: null,
  chapterLoading: false,
  settings: getDefaultSettings(),
  plan: null,
  planLoading: false,
  planProgress: null,
  lastNavigability: null,
  lastSeedSummary: null,
  undoStack: [],
  redoStack: [],
  multiSelected: new Set<number>(),
  sectionMap: null,
  selectedChapter: 1,
  selectedTab: 'world',
  enemiesSection: 'roster',
  enemiesSelectedId: null,
  enemiesChapter: 1,
  selectedSection: null,
  selectedScreen: null,
  focusTarget: null,
  modalOpen: null,
  viewMode: 'navigation',
  apiConnected: false,
  apiError: null,
  assets: null,
  fieldMetadata: null,
  screenVanilla: null,
  draggingScreen: null,

  // Tile Bank state
  tileBankData: null,
  tileBankLoading: false,
  selectedTileIndex: null,

  // Tile section walkability
  tileWalkability: null,
  tileWalkabilityLoading: false,

  // Tile section themes
  tileThemes: null,
  tileThemesLoading: false,

  // Shop economy state
  shopEconomy: null,
  shopEconomyLoading: false,
  shopEconomyError: null,

  // Inventory caps / EXP state
  inventoryCaps: null,
  inventoryCapsLoading: false,
  inventoryCapsError: null,

  // Items registry state (static metadata)
  items: null,
  itemsLoading: false,
  itemsError: null,

  // Allies state
  allies: null,
  alliesLoading: false,
  alliesError: null,

  // Troopers state
  troopers: null,
  troopersLoading: false,
  troopersError: null,

  expTable: null,
  expUsage: null,
  expLoading: false,
  expError: null,

  // Player Stats state
  playerStats: null,
  playerStatsLoading: false,
  playerStatsError: null,
  playerStatsPresets: null,
  playerStatsPreview: null,
  playerStatsPreviewLevel: 10,

  // Enemies state
  battleEnemies: null,
  enemyVanillaStats: null,
  encounterLineups: null,
  encounterLineupsVanilla: null,
  encounterGroups: null,
  encounterGroupsVanilla: null,
  enemiesLoading: false,
  enemiesError: null,
  selectableEnemies: [],

  // Edit log
  editLog: [],

  // Actions
  setRomLoaded: (loaded, filename, checksum, chapters) =>
    set({
      romLoaded: loaded,
      romFilename: filename ?? null,
      romChecksum: checksum ?? null,
      romChapters: chapters ?? [],
    }),

  setSettings: (newSettings) =>
    set((state) => ({ settings: { ...state.settings, ...newSettings } })),

  setPlan: (plan) => set({ plan }),

  setPlanLoading: (loading) => set({ planLoading: loading }),

  setSelectedChapter: (chapter) =>
    set({
      selectedChapter: chapter,
      selectedSection: null,
      selectedScreen: null,
      multiSelected: new Set<number>(),
    }),

  setSelectedTab: (tab) => set({ selectedTab: tab }),

  setEnemiesSection: (section) => set({ enemiesSection: section }),
  setEnemiesSelectedId: (id) => set({ enemiesSelectedId: id }),
  setEnemiesChapter: (ch) => set({ enemiesChapter: ch }),

  setSelectedSection: (section) => set({ selectedSection: section, selectedScreen: null }),

  setSelectedScreen: (screen) => set({ selectedScreen: screen }),

  setFocusTarget: (target) => set({ focusTarget: target, selectedTab: target.tab }),

  consumeFocusTarget: () => {
    const target = get().focusTarget;
    if (target) set({ focusTarget: null });
    return target;
  },

  setModalOpen: (modal) => set({ modalOpen: modal }),

  setViewMode: (mode) => set({ viewMode: mode }),

  regeneratePlan: async () => {
    const state = get();
    if (!state.romLoaded || !state.apiConnected) {
      set({ apiError: 'Please load a ROM and connect to the API first' });
      return;
    }

    set({ planLoading: true, apiError: null });
    try {
      await state.fetchPlanFromApi();
    } catch (error) {
      set({
        planLoading: false,
        apiError: error instanceof Error ? error.message : 'Failed to generate plan',
      });
    }
  },

  // API Actions
  checkApiConnection: async () => {
    try {
      const status = await api.getStatus();
      const connected = status.status === 'running';
      set({ apiConnected: connected, apiError: null });
      // Static field metadata needs no ROM — load it once the API is reachable.
      if (connected) {
        get().loadFieldMetadata();
        get().loadSelectableEnemies();
      }
    } catch (error) {
      set({ apiConnected: false, apiError: error instanceof Error ? error.message : 'Connection failed' });
    }
  },

  loadFieldMetadata: async () => {
    try {
      const meta = await api.getFieldMetadata();
      set({ fieldMetadata: meta });
    } catch (e) {
      console.error('Failed to load field metadata', e);
    }
  },

  loadScreenVanilla: async (chapterNum, screenIndex) => {
    try {
      const v = await api.getScreenVanilla(chapterNum, screenIndex);
      set({ screenVanilla: v });
    } catch (e) {
      console.error('Failed to load vanilla screen', e);
      set({ screenVanilla: null });
    }
  },

  uploadRom: async (file: File) => {
    set({ apiError: null });
    try {
      const response = await api.uploadRom(file);
      set({
        romLoaded: true,
        romFilename: response.filename,
        romChecksum: response.checksum,
        romChapters: response.chapters,
        selectedChapter: response.chapters.length > 0 ? response.chapters[0].chapter_num : 1,
      });
      // Auto-load first chapter
      const state = get();
      if (response.chapters.length > 0) {
        await state.loadChapterData(response.chapters[0].chapter_num);
      }
    } catch (error) {
      set({ apiError: error instanceof Error ? error.message : 'Failed to upload ROM' });
      throw error;
    }
  },

  loadDefaultRom: async () => {
    set({ apiError: null });
    try {
      const response = await api.loadDefaultRom();
      set({
        romLoaded: true,
        romFilename: response.filename,
        romChecksum: response.checksum,
        romChapters: response.chapters,
        selectedChapter: response.chapters.length > 0 ? response.chapters[0].chapter_num : 1,
      });
      const state = get();
      if (response.chapters.length > 0) {
        await state.loadChapterData(response.chapters[0].chapter_num);
      }
    } catch (error) {
      set({ apiError: error instanceof Error ? error.message : 'Failed to load default ROM' });
      throw error;
    }
  },

  checkRomStatus: async () => {
    try {
      const status = await api.getRomStatus();
      if (status.loaded) {
        set({
          romLoaded: true,
          romFilename: status.filename,
          romChapters: status.chapters,
        });
      }
    } catch (error) {
      console.warn('Failed to check ROM status:', error);
    }
  },

  loadChapterData: async (chapterNum: number) => {
    set({ chapterLoading: true, apiError: null });
    try {
      const data = await api.getChapterData(chapterNum);
      set({ chapterData: data, chapterLoading: false, selectedChapter: chapterNum });
    } catch (error) {
      set({
        chapterLoading: false,
        apiError: error instanceof Error ? error.message : 'Failed to load chapter data',
      });
    }
  },

  fetchPlanFromApi: async (seed?: number) => {
    const state = get();
    set({ planLoading: true, apiError: null });

    try {
      // Build config from current settings
      const config: Record<string, unknown> = {
        strategy: state.settings.strategy ?? 'cohesive',
        shuffling: {
          overworld: state.settings.shuffle_overworld,
          towns: state.settings.shuffle_towns,
          dungeons: state.settings.shuffle_dungeons,
          mazes: state.settings.randomize_mazes,
        },
        difficulty: {
          preset: state.settings.preset,
        },
        connectivity: {
          topology: state.settings.section_connection?.topology_weights ? 'branching' : 'linear',
          dungeon_last: state.settings.section_connection?.dungeon_always_last ?? true,
        },
        shop_randomization: {
          enabled: state.settings.shop_randomization?.enabled ?? true,
          randomize_items: state.settings.shop_randomization?.randomize_items ?? false,
          randomize_prices: state.settings.shop_randomization?.randomize_prices ?? true,
          price_variance: state.settings.shop_randomization?.price_variance ?? 0.25,
          randomize_magic_prices: state.settings.shop_randomization?.randomize_magic_prices ?? false,
        },
        enemy_randomization: {
          enabled: state.settings.enemy_randomization?.enabled ?? false,
          shuffle_lineups: state.settings.enemy_randomization?.shuffle_lineups ?? true,
          reassign_groups: state.settings.enemy_randomization?.reassign_groups ?? false,
          reward_jitter: state.settings.enemy_randomization?.reward_jitter ?? false,
        },
      };

      const response = await api.createPlan(seed, config);

      // Transform API response to our plan format
      const apiPlan = response.plan as Record<string, unknown>;
      const transformedPlan: RandomizationPlan = {
        meta: {
          version: '2.0.0',
          seed: response.seed,
          generated_at: new Date().toISOString(),
          rom_checksum: null,
          settings_hash: null,
          preset: state.settings.preset,
        },
        chapters: transformApiChapters(apiPlan),
        validation: {
          is_valid: response.is_valid,
          errors: response.errors,
          warnings: response.warnings,
        },
      };

      set({ plan: transformedPlan, lastNavigability: null, lastSeedSummary: null });

      // Apply the plan to in-memory ROM data so views show randomized world.
      // Runs as a server-side background job we poll, so a slow (minutes-long)
      // randomization on small cloud tiers can't hit a gateway/request timeout.
      try {
        set({ planProgress: 'Starting randomization…' });
        const previewResult = await pollApplyPreview((sec, phase) =>
          set({
            planProgress: `${phase ?? 'Randomizing'}… ${sec}s — this can take a couple of minutes on the server.`,
          })
        );
        set({
          lastNavigability: {
            ok: previewResult.navigability_ok ?? true,
            fragmentedChapters: previewResult.navigability?.fragmented_chapters ?? [],
          },
          lastSeedSummary: previewResult,
        });

        // Re-fetch the plan: strategies like "organic" populate the
        // world_plan/world_population/world_navigation only during
        // apply-preview (not create_plan), so the Flow tab and others
        // rely on this refresh to see any sections.
        try {
          const refreshed = await api.getPlan();
          const refreshedApiPlan = refreshed.plan as Record<string, unknown>;
          const refreshedPlan: RandomizationPlan = {
            meta: {
              version: '2.0.0',
              seed: refreshed.seed,
              generated_at: new Date().toISOString(),
              rom_checksum: null,
              settings_hash: null,
              preset: state.settings.preset,
            },
            chapters: transformApiChapters(refreshedApiPlan),
            validation: {
              is_valid: refreshed.is_valid,
              errors: refreshed.errors,
              warnings: refreshed.warnings,
            },
          };
          set({ plan: refreshedPlan });
        } catch (refreshError) {
          console.warn('Failed to re-fetch plan after preview:', refreshError);
        }

        // Load section map after apply-preview to get actual screen assignments
        await state.loadSectionMap();
      } catch (previewError) {
        // A hard preview failure means the strategy could NOT produce a
        // navigable map (e.g. an experimental/lab strategy that fails the
        // navigability gate, which returns HTTP 500). Surface it instead of
        // silently leaving the map unchanged. Organic's soft warnings return
        // HTTP 200 and never reach here. The outer catch sets apiError and
        // re-throws to the caller (the Randomize modal shows the message).
        throw previewError instanceof Error
          ? previewError
          : new Error('Randomization preview failed');
      }

      set({ planLoading: false, planProgress: null });

      // Reload chapter data to show randomized layout
      if (state.selectedChapter) {
        await state.loadChapterData(state.selectedChapter);
      }
    } catch (error) {
      set({
        planLoading: false,
        planProgress: null,
        apiError: error instanceof Error ? error.message : 'Failed to create plan',
      });
      throw error;
    }
  },

  loadAssetManifest: async () => {
    try {
      const manifest = await api.getAssetManifest();
      set({ assets: manifest });
    } catch (error) {
      console.warn('Failed to load asset manifest:', error);
    }
  },

  loadSectionMap: async () => {
    try {
      const sectionMap = await api.getSectionMap();
      set({ sectionMap: sectionMap as SectionMapData });
    } catch (error) {
      console.warn('Failed to load section map:', error);
      set({ sectionMap: null });
    }
  },

  // Drag-drop actions
  setDraggingScreen: (screen) => set({ draggingScreen: screen }),

  updateScreenNavigation: async (screenIndex, update) => {
    const state = get();
    if (!state.chapterData) {
      throw new Error('No chapter data loaded');
    }
    const chapter = state.selectedChapter;
    // Snapshot every screen's nav bytes: bidirectional edits also touch the
    // new target and the displaced old neighbour, and we only learn which
    // from the response.
    const before = new Map(
      state.chapterData.screens.map((s) => [s.index, navSnapshot(s)])
    );

    try {
      const response = await api.updateScreenNavigation(
        chapter,
        screenIndex,
        update
      );

      // Update local chapterData with the modified screens
      const updatedScreens = state.chapterData.screens.map((screen) => {
        const updated = response.screens.find((s) => s.index === screen.index);
        return updated || screen;
      });

      set({
        chapterData: {
          ...state.chapterData,
          screens: updatedScreens,
        },
      });

      const changed = response.screens.filter((s) => {
        const b = before.get(s.index);
        return b && JSON.stringify(b) !== JSON.stringify(navSnapshot(s));
      });
      if (changed.length) {
        pushJournal(set, {
          label: `nav edit #${screenIndex}`,
          undo: changed.map((s) => ({
            kind: 'nav' as const, chapter, screen: s.index, nav: before.get(s.index)!,
          })),
          redo: changed.map((s) => ({
            kind: 'nav' as const, chapter, screen: s.index, nav: navSnapshot(s),
          })),
        });
      }
    } catch (error) {
      set({
        apiError: error instanceof Error ? error.message : 'Failed to update navigation',
      });
      throw error;
    }
  },

  updateScreenTiles: async (screenIndex, update) => {
    const state = get();
    if (!state.chapterData) {
      throw new Error('No chapter data loaded');
    }
    const chapter = state.selectedChapter;
    const prev = state.chapterData.screens.find((s) => s.index === screenIndex);
    try {
      const response = await api.updateScreenTiles(
        chapter,
        screenIndex,
        update
      );
      const updatedScreens = state.chapterData.screens.map((screen) =>
        screen.index === response.screen.index ? response.screen : screen
      );
      set({
        chapterData: { ...state.chapterData, screens: updatedScreens },
      });
      if (
        prev &&
        (prev.top_tiles !== response.screen.top_tiles ||
          prev.bottom_tiles !== response.screen.bottom_tiles)
      ) {
        pushJournal(set, {
          label: `tiles #${screenIndex}`,
          undo: [{
            kind: 'tiles', chapter, screen: screenIndex,
            top_tiles: prev.top_tiles, bottom_tiles: prev.bottom_tiles,
          }],
          redo: [{
            kind: 'tiles', chapter, screen: screenIndex,
            top_tiles: response.screen.top_tiles,
            bottom_tiles: response.screen.bottom_tiles,
          }],
        });
      }
      return {
        datapointer_changed: response.datapointer_changed,
        chr_changed: response.chr_changed,
      };
    } catch (error) {
      set({
        apiError: error instanceof Error ? error.message : 'Failed to update tiles',
      });
      throw error;
    }
  },

  updateScreenFields: async (screenIndex, fields) => {
    const state = get();
    if (!state.chapterData) {
      throw new Error('No chapter data loaded');
    }
    const chapter = state.selectedChapter;
    const prev = state.chapterData.screens.find((s) => s.index === screenIndex);
    try {
      const response = await api.updateScreenFields(
        chapter,
        screenIndex,
        fields
      );
      const updatedScreens = state.chapterData.screens.map((screen) =>
        screen.index === response.screen.index ? response.screen : screen
      );
      set({
        chapterData: { ...state.chapterData, screens: updatedScreens },
      });
      if (prev) {
        const keys = Object.keys(fields) as (keyof ScreenFieldsUpdate)[];
        const changed = keys.filter(
          (k) => fields[k] !== undefined && prev[k] !== fields[k]
        );
        if (changed.length) {
          const pick = (src: ScreenData | typeof fields) =>
            Object.fromEntries(changed.map((k) => [k, src[k]])) as ScreenFieldsUpdate;
          pushJournal(set, {
            label: `fields #${screenIndex}`,
            undo: [{ kind: 'fields', chapter, screen: screenIndex, fields: pick(prev) }],
            redo: [{ kind: 'fields', chapter, screen: screenIndex, fields: pick(fields) }],
          });
        }
      }
    } catch (error) {
      set({
        apiError: error instanceof Error ? error.message : 'Failed to update fields',
      });
      throw error;
    }
  },

  toggleMultiSelect: (screenIndex) => {
    set((s) => {
      const next = new Set(s.multiSelected);
      if (next.has(screenIndex)) next.delete(screenIndex);
      else next.add(screenIndex);
      return { multiSelected: next };
    });
  },

  clearMultiSelect: () => set({ multiSelected: new Set<number>() }),

  bulkUpdateFields: async (fields) => {
    const state = get();
    const targets = [...state.multiSelected].sort((a, b) => a - b);
    if (!targets.length) return;
    journalGroup = {
      label: `bulk edit ${targets.length} screens`,
      undo: [],
      redo: [],
    };
    try {
      for (const idx of targets) {
        await state.updateScreenFields(idx, fields);
      }
    } finally {
      const group = journalGroup;
      journalGroup = null;
      if (group && group.redo.length) pushJournal(set, group);
    }
  },

  undoEdit: async () => {
    const state = get();
    const entry = state.undoStack[state.undoStack.length - 1];
    if (!entry) return;
    journalSuppressed = true;
    try {
      for (const op of entry.undo) {
        await applyJournalOp(op);
      }
    } finally {
      journalSuppressed = false;
    }
    set({
      undoStack: state.undoStack.slice(0, -1),
      redoStack: [...state.redoStack, entry],
    });
    await get().loadChapterData(get().selectedChapter);
  },

  redoEdit: async () => {
    const state = get();
    const entry = state.redoStack[state.redoStack.length - 1];
    if (!entry) return;
    journalSuppressed = true;
    try {
      for (const op of entry.redo) {
        await applyJournalOp(op);
      }
    } finally {
      journalSuppressed = false;
    }
    set({
      undoStack: [...state.undoStack, entry],
      redoStack: state.redoStack.slice(0, -1),
    });
    await get().loadChapterData(get().selectedChapter);
  },

  screenClipboard: null,

  copyScreen: (screenIndex) => {
    const state = get();
    const screen = state.chapterData?.screens.find((s) => s.index === screenIndex);
    if (!screen || !state.chapterData) return;
    set({
      screenClipboard: {
        fields: {
          objectset: screen.objectset,
          content: screen.content,
          event: screen.event,
          worldscreen_color: screen.worldscreen_color,
          sprites_color: screen.sprites_color,
          parent_world: screen.parent_world,
          ambient_sound: screen.ambient_sound,
          datapointer: screen.datapointer,
          exit_position: screen.exit_position,
          unknown: screen.unknown,
        },
        top_tiles: screen.top_tiles,
        bottom_tiles: screen.bottom_tiles,
        sourceChapter: state.chapterData.chapter_num,
        sourceIndex: screenIndex,
      },
    });
  },

  pasteScreen: async (screenIndex) => {
    const state = get();
    const clip = state.screenClipboard;
    if (!clip) return;
    journalGroup = { label: `paste #${screenIndex}`, undo: [], redo: [] };
    try {
      await state.updateScreenFields(screenIndex, clip.fields);
      await state.updateScreenTiles(screenIndex, {
        top_tiles: clip.top_tiles,
        bottom_tiles: clip.bottom_tiles,
      });
    } finally {
      const group = journalGroup;
      journalGroup = null;
      if (group && group.redo.length) pushJournal(set, group);
    }
  },

  revertScreenToVanilla: async (screenIndex) => {
    const state = get();
    if (!state.chapterData) return;
    const chapterNum = state.chapterData.chapter_num;
    const v = await api.getScreenVanilla(chapterNum, screenIndex);
    journalGroup = { label: `revert #${screenIndex}`, undo: [], redo: [] };
    try {
    await state.updateScreenFields(screenIndex, {
      objectset: v.objectset,
      content: v.content,
      event: v.event,
      worldscreen_color: v.worldscreen_color,
      sprites_color: v.sprites_color,
      parent_world: v.parent_world,
      ambient_sound: v.ambient_sound,
      datapointer: v.datapointer,
      exit_position: v.exit_position,
      unknown: v.unknown,
    });
    await state.updateScreenTiles(screenIndex, {
      top_tiles: v.top_tiles,
      bottom_tiles: v.bottom_tiles,
    });
    // Restore the 4 nav pointers one-sided (bidirectional=false): we are
    // reverting THIS screen's bytes, not editing the neighbours. The nav
    // endpoint only accepts real screen indices or -1 (disconnect =
    // 0xFF), so vanilla 0xFF/0xFE map to -1 / leave-as-is respectively.
    const current = state.chapterData.screens.find((s) => s.index === screenIndex);
    const navValue = (vanillaVal: number, currentVal: number | undefined) => {
      if (vanillaVal < 0xfe) return vanillaVal;
      if (currentVal !== undefined && currentVal < 0xfe) return -1;
      return undefined; // already blocked/building — keep
    };
    await state.updateScreenNavigation(screenIndex, {
      nav_right: navValue(v.nav_right, current?.nav_right),
      nav_left: navValue(v.nav_left, current?.nav_left),
      nav_down: navValue(v.nav_down, current?.nav_down),
      nav_up: navValue(v.nav_up, current?.nav_up),
      bidirectional: false,
    });
    } finally {
      const group = journalGroup;
      journalGroup = null;
      if (group && group.redo.length) pushJournal(set, group);
    }
  },

  // Tile Bank actions
  loadTileBankData: async () => {
    set({ tileBankLoading: true, apiError: null });
    try {
      const data = await api.getTileBank();
      set({ tileBankData: data.tiles, tileBankLoading: false });
    } catch (error) {
      set({
        tileBankLoading: false,
        apiError: error instanceof Error ? error.message : 'Failed to load tile bank',
      });
    }
  },

  setSelectedTileIndex: (index) => set({ selectedTileIndex: index }),

  loadTileWalkability: async () => {
    if (get().tileWalkability || get().tileWalkabilityLoading) return;
    set({ tileWalkabilityLoading: true });
    try {
      const r = await api.getTileSectionWalkability();
      set({ tileWalkability: r.sections, tileWalkabilityLoading: false });
    } catch (e) {
      console.error('Failed to load tilesection walkability', e);
      set({ tileWalkabilityLoading: false });
    }
  },

  loadTileThemes: async () => {
    if (get().tileThemes || get().tileThemesLoading) return;
    set({ tileThemesLoading: true });
    try {
      const r = await api.getTileSectionThemes();
      set({ tileThemes: r.themes, tileThemesLoading: false });
    } catch (e) {
      console.error('Failed to load tilesection themes', e);
      set({ tileThemesLoading: false });
    }
  },

  updateTileBankTile: async (index, minitiles) => {
    const state = get();
    set({ apiError: null });

    try {
      const response = await api.updateTileBankTile(index, minitiles);

      // Update local tileBankData with the modified tile
      if (state.tileBankData) {
        const updatedTiles = state.tileBankData.map((tile) =>
          tile.index === index
            ? { ...tile, minitiles: response.minitiles, rom_offset: response.rom_offset }
            : tile
        );
        set({ tileBankData: updatedTiles });
      }
    } catch (error) {
      set({
        apiError: error instanceof Error ? error.message : 'Failed to update tile',
      });
      throw error;
    }
  },

  navigateToTile: (index) => {
    set({
      selectedTileIndex: index,
      selectedTab: 'graphics',
    });
  },

  // Shop economy actions
  loadShopEconomy: async () => {
    set({ shopEconomyLoading: true, shopEconomyError: null });
    try {
      const data = await api.getShopEconomy();
      set({ shopEconomy: data, shopEconomyLoading: false });
    } catch (error) {
      set({ shopEconomyLoading: false, shopEconomyError: _maybeResetRomLoaded(set, error) });
    }
  },

  updateShopSlot: async (shopIndex, slotIndex, patch) => {
    const state = get();
    if (!state.shopEconomy) return;
    const prevShops = state.shopEconomy.shops;
    const itemsRegistry = state.items?.gameplay_items ?? [];
    const foundItem = patch.item_code !== undefined
      ? itemsRegistry.find((i) => i.id === patch.item_code)
      : null;
    const optimistic = prevShops.map((s) =>
      s.shop_index === shopIndex && s.slot_index === slotIndex
        ? {
            ...s,
            ...(patch.item_code !== undefined && {
              item_code: patch.item_code,
              item_code_hex: `0x${patch.item_code.toString(16).toUpperCase().padStart(2, '0')}`,
              item_label: foundItem?.name ?? `Item 0x${patch.item_code.toString(16).toUpperCase().padStart(2, '0')}`,
            }),
            ...(patch.base_price !== undefined && { base_price: patch.base_price }),
          }
        : s
    );
    set({ shopEconomy: { ...state.shopEconomy, shops: optimistic }, shopEconomyError: null });
    try {
      const resp = await api.patchShopSlot(shopIndex, slotIndex, patch);
      const confirmed = optimistic.map((s) =>
        s.shop_index === shopIndex && s.slot_index === slotIndex ? resp.slot : s
      );
      set({ shopEconomy: { ...state.shopEconomy, shops: confirmed } });
    } catch (error) {
      set({
        shopEconomy: { ...state.shopEconomy, shops: prevShops },
        shopEconomyError: error instanceof Error ? error.message : 'Shop slot update failed',
      });
      throw error;
    }
  },

  updateTrooperCost: async (cost) => {
    const state = get();
    // Optimistic update shopEconomy (if loaded)
    const prevShopCost = state.shopEconomy?.trooper_cost;
    if (state.shopEconomy) {
      set({ shopEconomy: { ...state.shopEconomy, trooper_cost: { ...prevShopCost!, cost } }, shopEconomyError: null });
    }
    // Optimistic update troopers (if loaded)
    const prevTrooperCost = state.troopers !== null ? state.troopers.trooper_cost : undefined;
    if (state.troopers !== null) {
      set({ troopers: { ...state.troopers!, trooper_cost: cost } });
    }
    try {
      const resp = await api.patchTrooperCost(cost);
      const cur = get();
      if (cur.shopEconomy) {
        set({ shopEconomy: { ...cur.shopEconomy, trooper_cost: resp.trooper } });
      }
      if (cur.troopers !== null) {
        set({ troopers: { ...cur.troopers!, trooper_cost: resp.trooper.cost } });
      }
    } catch (error) {
      const cur = get();
      if (cur.shopEconomy && prevShopCost !== undefined) {
        set({
          shopEconomy: { ...cur.shopEconomy, trooper_cost: prevShopCost },
          shopEconomyError: error instanceof Error ? error.message : 'Trooper cost update failed',
        });
      }
      if (cur.troopers !== null && prevTrooperCost !== undefined) {
        set({ troopers: { ...cur.troopers!, trooper_cost: prevTrooperCost } });
      }
      throw error;
    }
  },

  // Inventory caps actions (formerly mislabeled as "shops")
  loadInventoryCaps: async () => {
    set({ inventoryCapsLoading: true, inventoryCapsError: null });
    try {
      const data = await api.getInventoryCaps();
      set({ inventoryCaps: data, inventoryCapsLoading: false });
    } catch (error) {
      set({ inventoryCapsLoading: false, inventoryCapsError: _maybeResetRomLoaded(set, error) });
    }
  },

  loadItems: async () => {
    // Items registry is static metadata — no ROM required.
    const state = get();
    if (state.items || state.itemsLoading) return;
    set({ itemsLoading: true, itemsError: null });
    try {
      const data = await api.getItems();
      set({ items: data, itemsLoading: false });
    } catch (error) {
      set({
        itemsLoading: false,
        itemsError: error instanceof Error ? error.message : 'Failed to load items',
      });
    }
  },

  loadAllies: async () => {
    if (get().alliesLoading) return;
    set({ alliesLoading: true, alliesError: null });
    try {
      const data = await api.getAllies();
      set({ allies: data, alliesLoading: false });
    } catch (error) {
      set({ alliesLoading: false, alliesError: _maybeResetRomLoaded(set, error) });
    }
  },

  loadTroopers: async () => {
    if (get().troopersLoading) return;
    set({ troopersLoading: true, troopersError: null });
    try {
      const data = await api.getTroopers();
      set({ troopers: data, troopersLoading: false });
    } catch (error) {
      set({ troopersLoading: false, troopersError: _maybeResetRomLoaded(set, error) });
    }
  },

  updateInventoryCap: async (slotIndex, patch) => {
    const state = get();
    if (!state.inventoryCaps) return;
    const prev = state.inventoryCaps.slots;
    const optimistic = prev.map((s) =>
      s.slot_index === slotIndex
        ? { ...s, ...(patch.max_cap !== undefined && { max_cap: patch.max_cap }) }
        : s
    );
    set({ inventoryCaps: { ...state.inventoryCaps, slots: optimistic }, inventoryCapsError: null });
    try {
      const resp = await api.patchInventoryCap(slotIndex, patch);
      const confirmed = optimistic.map((s) => (s.slot_index === slotIndex ? resp.slot : s));
      set({ inventoryCaps: { ...state.inventoryCaps, slots: confirmed } });
    } catch (error) {
      set({
        inventoryCaps: { ...state.inventoryCaps, slots: prev },
        inventoryCapsError: error instanceof Error ? error.message : 'Failed to update cap',
      });
      throw error;
    }
  },

  // EXP table actions
  loadExpTable: async () => {
    set({ expLoading: true, expError: null });
    try {
      const data = await api.getExpTable();
      set({ expTable: data, expLoading: false });
    } catch (error) {
      set({ expLoading: false, expError: _maybeResetRomLoaded(set, error) });
    }
  },

  loadExpUsage: async () => {
    try {
      const data = await api.getExpUsage();
      set({ expUsage: data.usage });
    } catch (error) {
      set({
        expError: error instanceof Error ? error.message : 'Failed to load EXP usage',
      });
    }
  },

  updateExpEntry: async (index, value) => {
    const state = get();
    if (!state.expTable) return;

    // Optimistic
    const prevEntries = state.expTable.entries;
    const optimistic = prevEntries.map((e) => (e.index === index ? { ...e, value } : e));
    set({ expTable: { ...state.expTable, entries: optimistic }, expError: null });

    try {
      const resp = await api.patchExpEntry(index, value);
      const confirmed = optimistic.map((e) => (e.index === index ? resp.entry : e));
      set({ expTable: { ...state.expTable, entries: confirmed } });
    } catch (error) {
      set({
        expTable: { ...state.expTable, entries: prevEntries },
        expError: error instanceof Error ? error.message : 'Failed to update EXP entry',
      });
      throw error;
    }
  },

  // ---------------- Player Stats ----------------

  loadPlayerStats: async () => {
    set({ playerStatsLoading: true, playerStatsError: null });
    try {
      const data = await api.getPlayerStats();
      set({ playerStats: data, playerStatsLoading: false });
    } catch (error) {
      set({ playerStatsLoading: false, playerStatsError: _maybeResetRomLoaded(set, error) });
    }
  },

  loadPlayerStatsPresets: async () => {
    try {
      const { presets } = await api.getPlayerStatsPresets();
      set({ playerStatsPresets: presets });
    } catch (error) {
      set({ playerStatsError: error instanceof Error ? error.message : 'Failed to load presets' });
    }
  },

  loadPlayerStatsPreview: async (level) => {
    try {
      const data = await api.getPlayerStatsPreview(level);
      set({ playerStatsPreview: data });
    } catch (error) {
      set({ playerStatsError: error instanceof Error ? error.message : 'Failed to load preview' });
    }
  },

  setPlayerStatsPreviewLevel: (level) => {
    set({ playerStatsPreviewLevel: level });
    // Async preview refresh; ignore errors here (the loader sets them)
    get().loadPlayerStatsPreview(level).catch(() => {});
  },

  updatePlayerHp: async (level, value) => {
    const state = get();
    if (!state.playerStats) return;
    const prev = state.playerStats.current.hp[level - 1];
    // Optimistic
    const newHp = [...state.playerStats.current.hp];
    newHp[level - 1] = value;
    set({
      playerStats: {
        ...state.playerStats,
        current: { ...state.playerStats.current, hp: newHp },
      },
    });
    try {
      await api.patchPlayerHp(level, value);
      get().pushEditLog({
        ts: Date.now(),
        field: `HP[L${level}]`,
        rom_offset: `$${(0x1F734 + level - 1).toString(16).toUpperCase()}`,
        before: prev,
        after: value,
      });
      get().loadPlayerStatsPreview(state.playerStatsPreviewLevel).catch(() => {});
    } catch (error) {
      const rollback = [...state.playerStats.current.hp];
      rollback[level - 1] = prev;
      set({
        playerStats: {
          ...state.playerStats,
          current: { ...state.playerStats.current, hp: rollback },
        },
        playerStatsError: error instanceof Error ? error.message : 'HP update failed',
      });
      throw error;
    }
  },

  updateSwordIndex: async (level, value) => {
    const state = get();
    if (!state.playerStats) return;
    const prev = state.playerStats.current.sword_indices[level - 1];
    const next = [...state.playerStats.current.sword_indices];
    next[level - 1] = value;
    set({
      playerStats: {
        ...state.playerStats,
        current: { ...state.playerStats.current, sword_indices: next },
      },
    });
    try {
      await api.patchSwordIndex(level, value);
      get().pushEditLog({
        ts: Date.now(),
        field: `Sword index[L${level}]`,
        rom_offset: `$${(0x1F667 + level - 1).toString(16).toUpperCase()} high nibble`,
        before: prev,
        after: value,
      });
      get().loadPlayerStatsPreview(state.playerStatsPreviewLevel).catch(() => {});
    } catch (error) {
      const rollback = [...state.playerStats.current.sword_indices];
      rollback[level - 1] = prev;
      set({
        playerStats: {
          ...state.playerStats,
          current: { ...state.playerStats.current, sword_indices: rollback },
        },
        playerStatsError: error instanceof Error ? error.message : 'Sword index update failed',
      });
      throw error;
    }
  },

  updateRodIndex: async (level, value) => {
    const state = get();
    if (!state.playerStats) return;
    const prev = state.playerStats.current.rod_indices[level - 1];
    const next = [...state.playerStats.current.rod_indices];
    next[level - 1] = value;
    set({
      playerStats: {
        ...state.playerStats,
        current: { ...state.playerStats.current, rod_indices: next },
      },
    });
    try {
      await api.patchRodIndex(level, value);
      get().pushEditLog({
        ts: Date.now(),
        field: `Rod index[L${level}]`,
        rom_offset: `$${(0x1F667 + level - 1).toString(16).toUpperCase()} low nibble`,
        before: prev,
        after: value,
      });
      get().loadPlayerStatsPreview(state.playerStatsPreviewLevel).catch(() => {});
    } catch (error) {
      const rollback = [...state.playerStats.current.rod_indices];
      rollback[level - 1] = prev;
      set({
        playerStats: {
          ...state.playerStats,
          current: { ...state.playerStats.current, rod_indices: rollback },
        },
        playerStatsError: error instanceof Error ? error.message : 'Rod index update failed',
      });
      throw error;
    }
  },

  updateDamageValue: async (index, value) => {
    const state = get();
    if (!state.playerStats) return;
    const prev = state.playerStats.current.damage_values[index];
    const next = [...state.playerStats.current.damage_values];
    next[index] = value;
    set({
      playerStats: {
        ...state.playerStats,
        current: { ...state.playerStats.current, damage_values: next },
      },
    });
    try {
      const resp = await api.patchDamageValue(index, value);
      const cascade = `affects sword L${resp.cascade.sword.join(',')} + rod L${resp.cascade.rod.join(',')}`;
      get().pushEditLog({
        ts: Date.now(),
        field: `Damage value[idx ${index}]`,
        rom_offset: `$${(0x1F680 + index).toString(16).toUpperCase()}`,
        before: prev,
        after: value,
        cascade,
      });
      get().loadPlayerStatsPreview(state.playerStatsPreviewLevel).catch(() => {});
    } catch (error) {
      const rollback = [...state.playerStats.current.damage_values];
      rollback[index] = prev;
      set({
        playerStats: {
          ...state.playerStats,
          current: { ...state.playerStats.current, damage_values: rollback },
        },
        playerStatsError: error instanceof Error ? error.message : 'Damage value update failed',
      });
      throw error;
    }
  },

  applyPlayerStatsPreset: async (name) => {
    const state = get();
    set({ playerStatsError: null });
    try {
      const resp = await api.applyPlayerStatsPreset(name);
      set({
        playerStats: state.playerStats
          ? { ...state.playerStats, current: resp.current }
          : null,
      });
      get().pushEditLog({
        ts: Date.now(),
        field: `Preset: ${name}`,
        rom_offset: '$1F667–$1F74C',
        before: 0,
        after: 0,
        cascade: 'affects HP curve, damage indices, damage values',
      });
      get().loadPlayerStatsPreview(state.playerStatsPreviewLevel).catch(() => {});
    } catch (error) {
      set({ playerStatsError: error instanceof Error ? error.message : 'Preset failed' });
      throw error;
    }
  },

  applyPlayerStatsTransform: async (t) => {
    const state = get();
    set({ playerStatsError: null });
    try {
      const resp = await api.applyPlayerStatsTransform(t);
      set({
        playerStats: state.playerStats
          ? { ...state.playerStats, current: resp.current }
          : null,
      });
      const range = t.range_start !== undefined ? `[${t.range_start}-${t.range_end}]` : '';
      get().pushEditLog({
        ts: Date.now(),
        field: `Transform ${t.target} ${t.op}${range}`,
        rom_offset: '(bulk)',
        before: 0,
        after: 0,
        cascade: JSON.stringify(t.params),
      });
      get().loadPlayerStatsPreview(state.playerStatsPreviewLevel).catch(() => {});
    } catch (error) {
      set({ playerStatsError: error instanceof Error ? error.message : 'Transform failed' });
      throw error;
    }
  },

  // ---------------- Enemies ----------------

  loadEnemies: async () => {
    // Guard against concurrent fetches: EnemiesView and BattleRosterEditor both
    // prime the roster on mount, which would otherwise fire two GETs before the
    // first resolves and sets battleEnemies.
    if (get().enemiesLoading) return;
    set({ enemiesLoading: true, enemiesError: null });
    try {
      const r = await api.getEnemies();
      set({
        battleEnemies: r.enemies,
        enemyVanillaStats: r.vanilla ?? null,
        enemiesLoading: false,
      });
    } catch (error) {
      set({ enemiesLoading: false, enemiesError: _maybeResetRomLoaded(set, error) });
    }
  },

  loadSelectableEnemies: async () => {
    try {
      const r = await api.getSelectableEnemies();
      set({ selectableEnemies: r.enemies });
    } catch (error) {
      console.warn('Failed to load selectable enemies:', error);
    }
  },

  loadEncounterLineups: async () => {
    try {
      const r = await api.getAllEncounterLineups();
      set({ encounterLineups: r.current, encounterLineupsVanilla: r.vanilla });
    } catch (error) {
      set({ enemiesError: error instanceof Error ? error.message : 'Failed to load lineups' });
    }
  },

  loadEncounterGroups: async () => {
    try {
      const r = await api.getAllEncounterGroups();
      set({ encounterGroups: r.current, encounterGroupsVanilla: r.vanilla });
    } catch (error) {
      set({ enemiesError: error instanceof Error ? error.message : 'Failed to load groups' });
    }
  },

  updateLineupSlot: async (chapter, lineupIdx, slot, enemyId) => {
    const state = get();
    if (!state.encounterLineups) return;

    // Optimistic
    const prev = state.encounterLineups;
    const next = prev.map((ch) => {
      if (ch.chapter !== chapter) return ch;
      return {
        ...ch,
        lineups: ch.lineups.map((l) => {
          if (l.lineup_index !== lineupIdx) return l;
          return {
            ...l,
            slots: l.slots.map((s) => (s.slot === slot ? { ...s, enemy_id: enemyId } : s)),
          };
        }),
      };
    });
    set({ encounterLineups: next, enemiesError: null });

    try {
      const resp = await api.patchLineupSlot(chapter, lineupIdx, slot, enemyId);
      // Reconcile with backend (it provides resolved enemy_name and is_empty)
      const reconciled = next.map((ch) => {
        if (ch.chapter !== chapter) return ch;
        return {
          ...ch,
          lineups: ch.lineups.map((l) => {
            if (l.lineup_index !== lineupIdx) return l;
            return {
              ...l,
              slots: l.slots.map((s) => (s.slot === slot ? resp.result : s)),
            };
          }),
        };
      });
      set({ encounterLineups: reconciled });
      get().pushEditLog({
        ts: Date.now(),
        field: `Ch${chapter} Lineup ${lineupIdx} slot ${slot}`,
        rom_offset: `(lineup table)`,
        before: prev.find((c) => c.chapter === chapter)?.lineups[lineupIdx]?.slots[slot - 1]?.enemy_id ?? 0,
        after: enemyId,
      });
    } catch (error) {
      set({
        encounterLineups: prev,
        enemiesError: error instanceof Error ? error.message : 'Lineup update failed',
      });
      throw error;
    }
  },

  updateLineupStartByte: async (chapter, lineupIdx, value) => {
    const state = get();
    if (!state.encounterLineups) return;
    const prev = state.encounterLineups;
    const next = prev.map((ch) =>
      ch.chapter === chapter
        ? {
            ...ch,
            lineups: ch.lineups.map((l) =>
              l.lineup_index === lineupIdx ? { ...l, start_byte: value } : l
            ),
          }
        : ch
    );
    set({ encounterLineups: next, enemiesError: null });
    try {
      await api.patchLineupStartByte(chapter, lineupIdx, value);
      get().pushEditLog({
        ts: Date.now(),
        field: `Ch${chapter} Lineup ${lineupIdx} start_byte`,
        rom_offset: `(lineup table)`,
        before: prev.find((c) => c.chapter === chapter)?.lineups[lineupIdx]?.start_byte ?? 0,
        after: value,
      });
    } catch (error) {
      set({ encounterLineups: prev, enemiesError: error instanceof Error ? error.message : 'Start byte update failed' });
      throw error;
    }
  },

  updateEncounterGroup: async (chapter, entryIndex, patch) => {
    const state = get();
    if (!state.encounterGroups) return;
    const prev = state.encounterGroups;
    const next = prev.map((ch) =>
      ch.chapter === chapter
        ? {
            ...ch,
            entries: ch.entries.map((e) =>
              e.entry_index === entryIndex ? { ...e, ...patch } : e
            ),
          }
        : ch
    );
    set({ encounterGroups: next, enemiesError: null });
    try {
      const resp = await api.patchEncounterGroup(chapter, entryIndex, patch);
      const reconciled = next.map((ch) =>
        ch.chapter === chapter
          ? {
              ...ch,
              entries: ch.entries.map((e) =>
                e.entry_index === entryIndex ? resp.result : e
              ),
            }
          : ch
      );
      set({ encounterGroups: reconciled });
      get().pushEditLog({
        ts: Date.now(),
        field: `Ch${chapter} group entry ${entryIndex}`,
        rom_offset: `(encounter group)`,
        before: 0,
        after: 0,
        cascade: JSON.stringify(patch),
      });
    } catch (error) {
      set({ encounterGroups: prev, enemiesError: error instanceof Error ? error.message : 'Encounter group update failed' });
      throw error;
    }
  },

  updateEnemyStat: async (enemyId, patch) => {
    const state = get();
    if (!state.battleEnemies) return;
    const prev = state.battleEnemies;
    // Optimistic merge: patch keys are a subset of BattleEnemy's byte keys.
    const optimistic = prev.map((e) =>
      e.enemy_id === enemyId ? { ...e, ...patch } : e
    );
    set({ battleEnemies: optimistic, enemiesError: null });
    try {
      const resp = await api.patchEnemyStat(enemyId, patch);
      const stat = resp.stat;
      // Reconcile every byte from the server-confirmed record.
      const confirmed = optimistic.map((e) =>
        e.enemy_id === enemyId
          ? {
              ...e,
              ep: stat.ep, rupia: stat.rupia, bribe: stat.bribe,
              escape_trigger: stat.escape_trigger, action_prob: stat.action_prob,
              lineup_min: stat.lineup_min, action_prob2: stat.action_prob2,
              hp: stat.hp, atk: stat.atk, byte_9: stat.byte_9,
            }
          : e
      );
      set({ battleEnemies: confirmed });
      get().pushEditLog({
        ts: Date.now(),
        field: `Enemy 0x${enemyId.toString(16).toUpperCase().padStart(2, '0')} stats`,
        rom_offset: resp.stat.rom_offset,
        before: 0, after: 0,
        cascade: JSON.stringify(patch),
      });
    } catch (error) {
      set({
        battleEnemies: prev,
        enemiesError: error instanceof Error ? error.message : 'Enemy stat update failed',
      });
      throw error;
    }
  },

  pushEditLog: (entry) => {
    set((state) => ({ editLog: [...state.editLog, entry].slice(-200) }));
  },
  clearEditLog: () => set({ editLog: [] }),

  jumpToWorldScreen: async (chapter, screenIndex) => {
    const s = get();
    set({ selectedTab: 'world' });
    if (s.selectedChapter !== chapter || !s.chapterData) {
      await s.loadChapterData(chapter);
    }
    set({ selectedScreen: screenIndex });
  },
}));

// Kicks off the server-side apply-preview job and polls until it finishes.
// Reports elapsed seconds via onProgress so the UI can show a live counter
// instead of a frozen spinner. Throws on job error (surfaced in the modal).
async function pollApplyPreview(
  onProgress: (elapsedSeconds: number, phase: string | null) => void
): Promise<ApplyPreviewResult> {
  const { job_id } = await api.applyPlanPreviewAsync();
  const POLL_MS = 2000;
  // Hard safety cap so a wedged server job can't poll forever (~10 min).
  const MAX_POLLS = 300;
  for (let i = 0; i < MAX_POLLS; i++) {
    const status = await api.getApplyPreviewStatus(job_id);
    if (status.status === 'done') {
      if (!status.result) {
        throw new Error('Randomization finished but returned no result.');
      }
      return status.result;
    }
    if (status.status === 'error') {
      throw new Error(status.error || 'Randomization failed on the server.');
    }
    onProgress(Math.round(status.elapsed_seconds), status.phase ?? null);
    await new Promise((resolve) => setTimeout(resolve, POLL_MS));
  }
  throw new Error('Randomization timed out. Try another seed or strategy.');
}

// Helper to transform API response to our chapter format
function transformApiChapters(apiPlan: Record<string, unknown>): RandomizationPlan['chapters'] {
  const worldPlan = apiPlan.world_plan as Record<string, unknown> | undefined;
  const worldConnections = apiPlan.world_connections as Record<string, unknown> | undefined;

  if (!worldPlan) return [];

  const chapters = (worldPlan.chapters as unknown[]) || [];

  return chapters.map((ch: unknown) => {
    const chapter = ch as Record<string, unknown>;
    const chapterNum = chapter.chapter_num as number;

    // Get connections for this chapter
    const connChapters = (worldConnections?.chapters as unknown[]) || [];
    const chapterConn = connChapters.find(
      (c: unknown) => (c as Record<string, unknown>).chapter_num === chapterNum
    ) as Record<string, unknown> | undefined;

    const sections = (chapter.sections as unknown[]) || [];

    return {
      chapter_num: chapterNum,
      total_screens: chapter.total_screens as number,
      sections: sections.map((s: unknown) => {
        const section = s as Record<string, unknown>;
        return {
          section_id: String(section.section_id),
          type: (section.section_type as string)?.toLowerCase() || 'unknown',
          screen_count: section.target_screen_count as number,
          shape: section.shape as string,
          screens: [], // Would need screen data from population phase
        };
      }),
      connections: ((chapterConn?.connections as unknown[]) || []).map((c: unknown) => {
        const conn = c as Record<string, unknown>;
        return {
          from_section: String(conn.from_section),
          to_section: String(conn.to_section),
          method: (conn.method as string) || 'edge',
          screen: conn.from_screen as number,
        };
      }),
    };
  });
}
