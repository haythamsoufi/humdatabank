import { describe, it, expect, beforeEach, afterEach } from 'vitest';
import {
  RELEVANCE_COLLAPSED_LINE_COUNT,
  RELEVANCE_VISIBLE_LINE_LIMIT,
  shouldCollapseRuleText,
  syncAllRuleClamps,
  syncRuleClamp,
} from '../../../app/static/js/form_builder/modules/rules/rule-display-clamp.js';

function mountClamp(text) {
  document.body.innerHTML = `
    <div class="fb-rule-clamp" data-rule-clamp>
      <p class="fb-rule-clamp__text"><strong>Relevance:</strong> <span class="rule-display">${text}</span></p>
      <button type="button" class="fb-rule-clamp__toggle hidden" aria-expanded="false" data-show-more="Show more" data-show-less="Show less">Show more</button>
    </div>
  `;
  const wrap = document.querySelector('[data-rule-clamp]');
  const textEl = wrap.querySelector('.fb-rule-clamp__text');
  Object.defineProperty(textEl, 'clientWidth', { configurable: true, get: () => 180 });
  Object.defineProperty(textEl, 'scrollHeight', { configurable: true, get: () => 20 });
  return wrap;
}

describe('rule display clamp', () => {
  beforeEach(() => {
    document.body.innerHTML = '';
  });

  afterEach(() => {
    document.body.innerHTML = '';
  });

  it('keeps text of up to 5 lines fully visible', () => {
    expect(RELEVANCE_VISIBLE_LINE_LIMIT).toBe(5);
    expect(RELEVANCE_COLLAPSED_LINE_COUNT).toBe(2);
    expect(shouldCollapseRuleText(1)).toBe(false);
    expect(shouldCollapseRuleText(2)).toBe(false);
    expect(shouldCollapseRuleText(5)).toBe(false);
    expect(shouldCollapseRuleText(6)).toBe(true);
  });

  it('does not collapse a 5-line rule summary', () => {
    const wrap = mountClamp('Country is in {Panama, Eswatini}');
    syncRuleClamp(wrap, () => 5);
    expect(wrap.classList.contains('is-collapsed')).toBe(false);
    expect(wrap.querySelector('.fb-rule-clamp__toggle').classList.contains('hidden')).toBe(true);
  });

  it('collapses a longer rule summary to 2 lines and expands on Show more', () => {
    const wrap = mountClamp('Country is in {Panama, Eswatini, Madagascar, Mozambique, Zimbabwe}');
    syncAllRuleClamps();
    syncRuleClamp(wrap, () => 8);
    const toggle = wrap.querySelector('.fb-rule-clamp__toggle');
    expect(wrap.classList.contains('is-collapsed')).toBe(true);
    expect(toggle.classList.contains('hidden')).toBe(false);
    expect(toggle.textContent).toBe('Show more');

    toggle.click();
    expect(wrap.classList.contains('is-expanded')).toBe(true);
    expect(wrap.classList.contains('is-collapsed')).toBe(false);
    expect(toggle.textContent).toBe('Show less');
    expect(toggle.getAttribute('aria-expanded')).toBe('true');
  });

  it('clamps a long validation summary the same way as relevance', () => {
    document.body.innerHTML = `
      <div class="fb-rule-clamp" data-rule-clamp>
        <p class="fb-rule-clamp__text"><strong>Validation:</strong> <span class="rule-display">Must be greater than or equal to the sum of selected items</span></p>
        <button type="button" class="fb-rule-clamp__toggle hidden" aria-expanded="false" data-show-more="Show more" data-show-less="Show less">Show more</button>
      </div>
    `;
    const wrap = document.querySelector('[data-rule-clamp]');
    const textEl = wrap.querySelector('.fb-rule-clamp__text');
    Object.defineProperty(textEl, 'clientWidth', { configurable: true, get: () => 180 });
    Object.defineProperty(textEl, 'scrollHeight', { configurable: true, get: () => 20 });
    syncRuleClamp(wrap, () => 8);
    expect(wrap.classList.contains('is-collapsed')).toBe(true);
    expect(wrap.querySelector('.fb-rule-clamp__toggle').classList.contains('hidden')).toBe(false);
  });
});
