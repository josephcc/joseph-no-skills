import { useState } from 'react';
import { selectionOffsets, snapToWords } from './spans';

/** Select a verbatim span from the text ta.py will slice, either a turn or a stored extract. */
export function WordRangePicker({ text, existing, submitLabel, onSubmit, onCancel }: {
  text: string;
  existing?: string;
  submitLabel: string;
  onSubmit: (start: number, end: number) => void;
  onCancel: () => void;
}) {
  const [range, setRange] = useState<{ start: number; end: number } | null>(null);
  const capture = (source: HTMLElement) => {
    const selection = selectionOffsets(source);
    setRange(selection ? snapToWords(text, selection.start, selection.end) : null);
  };
  const preview = range ? text.slice(range.start, range.end) : existing;
  const submit = () => {
    if (!range) return;
    // DOM offsets count UTF-16 units. The script slices Python strings by Unicode code point.
    const start = Array.from(text.slice(0, range.start)).length;
    onSubmit(start, start + Array.from(text.slice(range.start, range.end)).length);
  };
  return (
    <>
      <blockquote className="wb-insp-quote" onPointerUp={(e) => capture(e.currentTarget)} onKeyUp={(e) => capture(e.currentTarget)}>
        {text}
      </blockquote>
      {preview && (
        <div className="wb-field">
          <label>the quote as it would read ({preview.trim().split(/\s+/).length} words)</label>
          <blockquote className="wb-trim-preview">{preview}</blockquote>
        </div>
      )}
      <div className="wb-actions">
        <button type="button" className="wb-btn wb-btn-primary" disabled={!range} onClick={submit}>{submitLabel}</button>
        <button type="button" className="wb-btn wb-btn-ghost" onClick={onCancel}>cancel</button>
      </div>
    </>
  );
}
