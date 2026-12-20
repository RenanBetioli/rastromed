import {defineTheme} from '@astryxdesign/core/theme';
import {stoneTheme} from '@astryxdesign/theme-stone';

/**
 * RastroMED: stone's warm editorial base with the signal-orange accent used
 * across the RastroMED project pages. Light/dark tuple: [light, dark].
 */
export const rastromedTheme = defineTheme({
  name: 'rastromed',
  extends: stoneTheme,
  tokens: {
    '--color-accent': ['#c2410c', '#ff9057'],
    '--color-accent-muted': ['#c2410c1f', '#ff905724'],
    '--color-text-accent': ['#9a3412', '#ffb08a'],
    '--color-icon-accent': ['#c2410c', '#ff9057'],
    '--color-on-accent': ['#ffffff', '#1b1b21'],
  },
  components: {
    'progress-bar-fill': {
      'variant:accent': {backgroundColor: 'var(--color-accent)'},
    },
  },
});
