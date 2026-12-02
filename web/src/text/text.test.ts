import { describe, expect, test } from 'vitest';
import { ATTENTION_TEXT } from './attention';
import { FLAG_PLAIN, FLAG_TEXT } from './flags';
import { CANCEL_REASON_TEXT, CORRECTION_REASON_TEXT, DECLINE_REASON_TEXT, NOT_PERFORMED_REASON_TEXT,
  RECOLLECTION_REASON_TEXT, RELEASE_REASON_TEXT, WITHDRAWAL_REASON_TEXT } from './reasons';
import { STATUS_TEXT, URGENCY_TEXT } from './statuses';
import { TEXT } from './en';

const nonEmpty = (r: Record<string, string>) => Object.values(r).every((s) => s.trim().length > 3);

describe('text catalogue', () => {
  test('attention_text_for_timer_failed', () => {
    expect(ATTENTION_TEXT.TIMER_FAILED).toBe("Our system could not process this order's reminders — support has been told.");
  });

  test('every_table_has_words_for_every_value', () => {
    expect(Object.keys(ATTENTION_TEXT)).toHaveLength(15);
    expect(Object.keys(STATUS_TEXT)).toHaveLength(12);
    expect(Object.keys(FLAG_TEXT)).toHaveLength(7);
    expect(Object.keys(FLAG_PLAIN)).toHaveLength(7);
    for (const t of [ATTENTION_TEXT, FLAG_PLAIN, CANCEL_REASON_TEXT, CORRECTION_REASON_TEXT, DECLINE_REASON_TEXT,
      NOT_PERFORMED_REASON_TEXT, RECOLLECTION_REASON_TEXT, RELEASE_REASON_TEXT, WITHDRAWAL_REASON_TEXT]) {
      expect(nonEmpty(t)).toBe(true);
    }
    for (const t of [STATUS_TEXT, FLAG_TEXT, URGENCY_TEXT]) {
      for (const entry of Object.values(t)) {
        expect(entry.label.length).toBeGreaterThan(2);
        expect(entry.icon).toBeTruthy();
        expect(entry.tone).toBeTruthy();
      }
    }
  });

  test('patient_flag_words_are_plain', () => {
    expect(FLAG_PLAIN.HIGH).toBe("Higher than the lab's usual range");
    expect(FLAG_PLAIN.LOW).toBe("Lower than the lab's usual range");
    for (const words of Object.values(FLAG_PLAIN)) expect(words).not.toMatch(/\b(HIGH|LOW|CRITICAL|ABNORMAL)\b/);
  });

  test('order_reference_and_lab_code_labels_differ', () => {
    expect(TEXT.labels.orderReference).toBe('Order reference');
    expect(TEXT.labels.labCode).toBe('Code to show at the lab');
  });
});
