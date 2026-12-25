import { useEffect, useState } from 'react';
import { api } from '../../api/client';
import { useRandomizerStore } from '../../store';

type StrategyOption = {
  name: string;
  description: string;
  source: 'built-in' | 'lab';
};

export function RandomizeModal() {
  const modalOpen = useRandomizerStore(s => s.modalOpen);
  const setModalOpen = useRandomizerStore(s => s.setModalOpen);
  const fetchPlanFromApi = useRandomizerStore(s => s.fetchPlanFromApi);
  const planLoading = useRandomizerStore(s => s.planLoading);
  const planProgress = useRandomizerStore(s => s.planProgress);
  const romLoaded = useRandomizerStore(s => s.romLoaded);
  const apiConnected = useRandomizerStore(s => s.apiConnected);
  const settings = useRandomizerStore(s => s.settings);
  const setSettings = useRandomizerStore(s => s.setSettings);
  const setSelectedTab = useRandomizerStore(s => s.setSelectedTab);

  const [seed, setSeed] = useState<string>('');
  const [useRandomSeed, setUseRandomSeed] = useState(true);
  const [strategies, setStrategies] = useState<StrategyOption[]>([]);
  const [strategiesError, setStrategiesError] = useState<string | null>(null);
  const [randomizeError, setRandomizeError] = useState<string | null>(null);
  const [navWarning, setNavWarning] = useState<string | null>(null);

  useEffect(() => {
    if (modalOpen !== 'randomize') return;
    let cancelled = false;
    api
      .getStrategies()
      .then((res) => {
        if (cancelled) return;
        setStrategies(res.strategies);
        setStrategiesError(null);
      })
      .catch((err) => {
        if (cancelled) return;
        setStrategiesError(err instanceof Error ? err.message : String(err));
      });
    return () => {
      cancelled = true;
    };
  }, [modalOpen]);

  if (modalOpen !== 'randomize') return null;

  const shopSettings = settings.shop_randomization ?? {
    enabled: true,
    randomize_items: false,
    randomize_prices: true,
    price_variance: 0.25,
    randomize_magic_prices: false,
  };
  const setShopSettings = (patch: Partial<typeof shopSettings>) =>
    setSettings({ shop_randomization: { ...shopSettings, ...patch } });

  const enemySettings = settings.enemy_randomization ?? {
    enabled: false,
    shuffle_lineups: true,
    reassign_groups: false,
    reward_jitter: false,
  };
  const setEnemySettings = (patch: Partial<typeof enemySettings>) =>
    setSettings({ enemy_randomization: { ...enemySettings, ...patch } });

  const activeStrategy = settings.strategy ?? 'cohesive';
  const activeStrategyInfo = strategies.find((s) => s.name === activeStrategy);

  const handleRandomize = async () => {
    const seedValue = useRandomSeed ? undefined : parseInt(seed, 10) || undefined;
    setRandomizeError(null);
    setNavWarning(null);
    try {
      await fetchPlanFromApi(seedValue);
      // Honest navigability gate: if the generated world is more fragmented
      // than the original game, keep the modal open and warn instead of
      // silently presenting an unplayable map.
      const nav = useRandomizerStore.getState().lastNavigability;
      if (nav && !nav.ok) {
        const chs = nav.fragmentedChapters.join(', ');
        setNavWarning(
          'The generated map is more fragmented than the original game' +
            (chs ? ` (chapter${nav.fragmentedChapters.length > 1 ? 's' : ''} ${chs} have unreachable areas)` : '') +
            '. It may not be fully playable — try another seed or strategy. ' +
            'You can still close this dialog to use it as-is.',
        );
        return;
      }
      setModalOpen(null);
      // Switch to the Randomize tab to show the randomized plan flow.
      setSelectedTab('randomize');
    } catch (error) {
      // Keep the modal open and show why randomization produced no result
      // (e.g. an experimental strategy that failed the navigability gate).
      console.error('Randomization failed:', error);
      setRandomizeError(
        error instanceof Error ? error.message : 'Randomization failed',
      );
    }
  };

  const handleClose = () => {
    setModalOpen(null);
  };

  const canRandomize = romLoaded && apiConnected && !planLoading;

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center">
      {/* Backdrop */}
      <div
        className="absolute inset-0 bg-black/60 backdrop-blur-sm"
        onClick={handleClose}
      />

      {/* Modal */}
      <div className="relative bg-slate-800 border border-slate-700 rounded-lg shadow-xl w-full max-w-md mx-4">
        {/* Header */}
        <div className="flex items-center justify-between px-6 py-4 border-b border-slate-700">
          <h2 className="text-lg font-semibold text-slate-200">Randomize Game</h2>
          <button
            onClick={handleClose}
            className="text-slate-400 hover:text-slate-200 transition-colors"
          >
            <span className="text-xl">&times;</span>
          </button>
        </div>

        {/* Content */}
        <div className="px-6 py-4 space-y-4">
          {/* Strategy Selector */}
          <div>
            <label className="block text-sm text-slate-400 mb-1">Strategy</label>
            <select
              value={activeStrategy}
              onChange={(e) => setSettings({ strategy: e.target.value })}
              className="w-full px-3 py-2 bg-slate-700 border border-slate-600 rounded text-slate-200 focus:outline-none focus:border-blue-500"
            >
              {strategies.length === 0 && (
                <>
                  <option value="cohesive">cohesive</option>
                  <option value="organic">organic</option>
                  <option value="classic">classic</option>
                </>
              )}
              {strategies.map((s) => (
                <option key={s.name} value={s.name}>
                  {s.name}
                  {s.source === 'lab' ? ' (experimental)' : ''}
                </option>
              ))}
            </select>
            <p className="text-xs text-slate-500 mt-1">
              {strategiesError
                ? `Could not load strategies: ${strategiesError}`
                : activeStrategyInfo?.description ||
                  'Loading strategies\u2026'}
            </p>
            {activeStrategyInfo?.source === 'lab' && (
              <p className="text-xs text-amber-400 mt-1">
                &#9888; Experimental research strategy &mdash; may fail
                navigability validation and produce no changes.
              </p>
            )}
          </div>

          {/* Seed Input */}
          <div>
            <label className="flex items-center gap-2 mb-2">
              <input
                type="checkbox"
                checked={useRandomSeed}
                onChange={(e) => setUseRandomSeed(e.target.checked)}
                className="rounded border-slate-600 bg-slate-700 text-blue-500 focus:ring-blue-500"
              />
              <span className="text-sm text-slate-300">Use random seed</span>
            </label>

            {!useRandomSeed && (
              <div>
                <label className="block text-sm text-slate-400 mb-1">Seed</label>
                <input
                  type="text"
                  value={seed}
                  onChange={(e) => setSeed(e.target.value.replace(/\D/g, ''))}
                  placeholder="Enter numeric seed"
                  className="w-full px-3 py-2 bg-slate-700 border border-slate-600 rounded text-slate-200 placeholder-slate-500 focus:outline-none focus:border-blue-500"
                />
              </div>
            )}
          </div>

          {/* Options Section */}
          <div className="border-t border-slate-700 pt-4">
            <h3 className="text-sm font-semibold text-slate-400 uppercase tracking-wide mb-3">
              Randomization Options
            </h3>

            <div className="space-y-3">
              <label className="flex items-center gap-3">
                <input
                  type="checkbox"
                  checked={settings.shuffle_overworld}
                  onChange={(e) => setSettings({ shuffle_overworld: e.target.checked })}
                  className="rounded border-slate-600 bg-slate-700 text-blue-500 focus:ring-blue-500"
                />
                <span className="text-sm text-slate-300">Shuffle Overworld</span>
              </label>

              <label className="flex items-center gap-3">
                <input
                  type="checkbox"
                  checked={settings.shuffle_towns}
                  onChange={(e) => setSettings({ shuffle_towns: e.target.checked })}
                  className="rounded border-slate-600 bg-slate-700 text-blue-500 focus:ring-blue-500"
                />
                <span className="text-sm text-slate-300">Shuffle Towns</span>
              </label>

              <label className="flex items-center gap-3">
                <input
                  type="checkbox"
                  checked={settings.shuffle_dungeons}
                  onChange={(e) => setSettings({ shuffle_dungeons: e.target.checked })}
                  className="rounded border-slate-600 bg-slate-700 text-blue-500 focus:ring-blue-500"
                />
                <span className="text-sm text-slate-300">Shuffle Dungeons</span>
              </label>

              <label className="flex items-center gap-3">
                <input
                  type="checkbox"
                  checked={settings.randomize_mazes}
                  onChange={(e) => setSettings({ randomize_mazes: e.target.checked })}
                  className="rounded border-slate-600 bg-slate-700 text-blue-500 focus:ring-blue-500"
                />
                <span className="text-sm text-slate-300">Randomize Mazes</span>
              </label>
            </div>
          </div>

          {/* Shops Section */}
          <div className="border-t border-slate-700 pt-4">
            <h3 className="text-sm font-semibold text-slate-400 uppercase tracking-wide mb-3">
              Shops
            </h3>
            <div className="space-y-3">
              <label className="flex items-center gap-3">
                <input
                  type="checkbox"
                  checked={shopSettings.enabled}
                  onChange={(e) => setShopSettings({ enabled: e.target.checked })}
                  className="rounded border-slate-600 bg-slate-700 text-blue-500 focus:ring-blue-500"
                />
                <span className="text-sm text-slate-300">Randomize Shops</span>
              </label>

              {shopSettings.enabled && (
                <div className="ml-6 space-y-3">
                  <label className="flex items-center gap-3">
                    <input
                      type="checkbox"
                      checked={shopSettings.randomize_items}
                      onChange={(e) => setShopSettings({ randomize_items: e.target.checked })}
                      className="rounded border-slate-600 bg-slate-700 text-blue-500 focus:ring-blue-500"
                    />
                    <span className="text-sm text-slate-300">Shuffle items between shops</span>
                  </label>

                  <label className="flex items-center gap-3">
                    <input
                      type="checkbox"
                      checked={shopSettings.randomize_prices}
                      onChange={(e) => setShopSettings({ randomize_prices: e.target.checked })}
                      className="rounded border-slate-600 bg-slate-700 text-blue-500 focus:ring-blue-500"
                    />
                    <span className="text-sm text-slate-300">Randomize prices</span>
                  </label>

                  {shopSettings.randomize_prices && (
                    <label className="flex items-center gap-3 ml-6">
                      <span className="text-sm text-slate-400 w-32">
                        Price variance ±{Math.round(shopSettings.price_variance * 100)}%
                      </span>
                      <input
                        type="range"
                        min={0}
                        max={100}
                        step={5}
                        value={Math.round(shopSettings.price_variance * 100)}
                        onChange={(e) =>
                          setShopSettings({ price_variance: Number(e.target.value) / 100 })
                        }
                        className="flex-1 accent-blue-500"
                      />
                    </label>
                  )}

                  <label className="flex items-center gap-3">
                    <input
                      type="checkbox"
                      checked={shopSettings.randomize_magic_prices}
                      onChange={(e) =>
                        setShopSettings({ randomize_magic_prices: e.target.checked })
                      }
                      className="rounded border-slate-600 bg-slate-700 text-blue-500 focus:ring-blue-500"
                    />
                    <span className="text-sm text-slate-300">Randomize magic-shop prices</span>
                  </label>

                </div>
              )}
            </div>
          </div>

          {/* Enemies Section */}
          <div className="border-t border-slate-700 pt-4">
            <h3 className="text-sm font-semibold text-slate-400 uppercase tracking-wide mb-3">
              Enemies
            </h3>
            <div className="space-y-3">
              <label className="flex items-center gap-3">
                <input
                  type="checkbox"
                  checked={enemySettings.enabled}
                  onChange={(e) => setEnemySettings({ enabled: e.target.checked })}
                  className="rounded border-slate-600 bg-slate-700 text-blue-500 focus:ring-blue-500"
                />
                <span className="text-sm text-slate-300">Randomize Encounters</span>
              </label>

              {enemySettings.enabled && (
                <div className="ml-6 space-y-3">
                  <label className="flex items-center gap-3">
                    <input
                      type="checkbox"
                      checked={enemySettings.shuffle_lineups}
                      onChange={(e) => setEnemySettings({ shuffle_lineups: e.target.checked })}
                      className="rounded border-slate-600 bg-slate-700 text-blue-500 focus:ring-blue-500"
                    />
                    <span className="text-sm text-slate-300">
                      Shuffle battle lineups (same enemies per chapter, remixed groups)
                    </span>
                  </label>

                  <label className="flex items-center gap-3">
                    <input
                      type="checkbox"
                      checked={enemySettings.reassign_groups}
                      onChange={(e) => setEnemySettings({ reassign_groups: e.target.checked })}
                      className="rounded border-slate-600 bg-slate-700 text-blue-500 focus:ring-blue-500"
                    />
                    <span className="text-sm text-slate-300">
                      Re-roll screen encounters (within each chapter&apos;s enemy pool)
                    </span>
                  </label>

                  <label className="flex items-center gap-3">
                    <input
                      type="checkbox"
                      checked={enemySettings.reward_jitter}
                      onChange={(e) => setEnemySettings({ reward_jitter: e.target.checked })}
                      className="rounded border-slate-600 bg-slate-700 text-blue-500 focus:ring-blue-500"
                    />
                    <span className="text-sm text-slate-300">
                      Jitter drop rewards (±1 reward group)
                    </span>
                  </label>
                </div>
              )}
            </div>
          </div>

          {/* Preset */}
          <div className="border-t border-slate-700 pt-4">
            <label className="block text-sm text-slate-400 mb-2">Preset</label>
            <select
              value={settings.preset}
              onChange={(e) => setSettings({ preset: e.target.value as typeof settings.preset })}
              className="w-full px-3 py-2 bg-slate-700 border border-slate-600 rounded text-slate-200 focus:outline-none focus:border-blue-500"
            >
              <option value="standard">Standard</option>
              <option value="minimal">Minimal</option>
              <option value="chaotic">Chaotic</option>
            </select>
          </div>

          {/* Status Messages */}
          {!romLoaded && (
            <div className="bg-yellow-500/10 border border-yellow-500/30 rounded p-3 text-sm text-yellow-300">
              Please import a ROM file first
            </div>
          )}
          {!apiConnected && (
            <div className="bg-red-500/10 border border-red-500/30 rounded p-3 text-sm text-red-300">
              API is not connected
            </div>
          )}
          {randomizeError && (
            <div className="bg-red-500/10 border border-red-500/30 rounded p-3 text-sm text-red-300">
              <div className="font-medium mb-1">Randomization failed</div>
              {randomizeError}
            </div>
          )}
          {navWarning && (
            <div className="bg-amber-500/10 border border-amber-500/30 rounded p-3 text-sm text-amber-300">
              <div className="font-medium mb-1">&#9888; Navigability warning</div>
              {navWarning}
            </div>
          )}
          {planLoading && planProgress && (
            <div className="bg-purple-500/10 border border-purple-500/30 rounded p-3 text-sm text-purple-200">
              <div className="flex items-center gap-2">
                <span className="animate-spin">&#9696;</span>
                <span>{planProgress}</span>
              </div>
            </div>
          )}
        </div>

        {/* Footer */}
        <div className="flex items-center justify-end gap-3 px-6 py-4 border-t border-slate-700">
          <button
            onClick={handleClose}
            className="px-4 py-2 text-sm text-slate-300 hover:text-slate-100 transition-colors"
          >
            Cancel
          </button>
          <button
            onClick={handleRandomize}
            disabled={!canRandomize}
            className={`px-4 py-2 text-sm rounded font-medium transition-colors ${
              canRandomize
                ? 'bg-purple-600 hover:bg-purple-500 text-white'
                : 'bg-slate-600 text-slate-400 cursor-not-allowed'
            }`}
          >
            {planLoading ? (
              <span className="flex items-center gap-2">
                <span className="animate-spin">&#9696;</span>
                Randomizing...
              </span>
            ) : (
              'Randomize'
            )}
          </button>
        </div>
      </div>
    </div>
  );
}
