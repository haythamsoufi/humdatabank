/**
 * Keep these cases aligned with tests/unit/test_utils/test_matrix_column_total.py.
 */
import { describe, it, expect } from 'vitest';
import {
  __columnHasEntry,
  __columnTotalMismatch,
  __columnTotalTarget,
} from '../../../app/static/js/forms/modules/matrix/totals.js';

describe('column total target', () => {
  it('reads the rule from the column', () => {
    expect(__columnTotalTarget({ total_must_equal: 100 })).toBe(100);
    expect(__columnTotalTarget({ total_must_equal: '100' })).toBe(100);
    expect(__columnTotalTarget({ total_must_equal: 0 })).toBe(0);
  });

  it('ignores columns without a usable rule', () => {
    expect(__columnTotalTarget({ name: 'x' })).toBeNull();
    expect(__columnTotalTarget({ total_must_equal: '' })).toBeNull();
    expect(__columnTotalTarget({ total_must_equal: true })).toBeNull();
    expect(__columnTotalTarget({ total_must_equal: 'abc' })).toBeNull();
    expect(__columnTotalTarget(null)).toBeNull();
  });
});

describe('column total mismatch', () => {
  it('passes exact and rounding-noise totals', () => {
    expect(__columnTotalMismatch(100, 100, true)).toBe(false);
    expect(__columnTotalMismatch(99.999, 100, true)).toBe(false);
  });

  it('flags a total that misses the target', () => {
    expect(__columnTotalMismatch(90, 100, true)).toBe(true);
    expect(__columnTotalMismatch(0, 100, true)).toBe(true);
  });

  it('never flags an untouched column or one without a rule', () => {
    expect(__columnTotalMismatch(0, 100, false)).toBe(false);
    expect(__columnTotalMismatch(90, null, true)).toBe(false);
  });
});

describe('column has entry', () => {
  const config = { columns: [{ name: 'pct' }, { name: 'other' }] };

  it('counts a zero but not a blank', () => {
    expect(__columnHasEntry({ All_pct: '0' }, config, 'pct')).toBe(true);
    expect(__columnHasEntry({ All_pct: '' }, config, 'pct')).toBe(false);
    expect(__columnHasEntry({}, config, 'pct')).toBe(false);
  });

  it('only looks at the named column and skips filtered rows', () => {
    expect(__columnHasEntry({ All_other: '5' }, config, 'pct')).toBe(false);
    expect(__columnHasEntry({ All_pct: '5' }, config, 'pct', new Set(['All']))).toBe(false);
  });
});
