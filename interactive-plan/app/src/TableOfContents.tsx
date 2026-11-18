import { useEffect, useRef, useState, type RefObject } from 'react';
import { activeContentsId, type ContentsEntry } from './contents';
import { jumpToAnchor } from './peek';

export function TableOfContents({ entries, root }: { entries: ContentsEntry[]; root: RefObject<HTMLElement> }) {
  const navRef = useRef<HTMLElement>(null);
  const [active, setActive] = useState<string | null>(null);
  const baseLevel = Math.min(...entries.map((h) => h.level));

  useEffect(() => {
    const doc = root.current;
    const nav = navRef.current;
    if (!doc || !nav) return;
    const header = doc.closest('.ip-app')?.querySelector('.ip-header');
    const headings = entries.flatMap((h) => {
      const el = doc.querySelector<HTMLElement>(`#${CSS.escape(h.id)}`);
      return el ? [{ id: h.id, el }] : [];
    });
    let frame = 0;
    const update = () => {
      frame = 0;
      const headerBottom = header?.getBoundingClientRect().bottom ?? 0;
      nav.style.setProperty('--ip-toc-top', `${Math.max(0, headerBottom) + 16}px`);
      const atEnd = window.scrollY > 0 && window.scrollY + window.innerHeight >= document.documentElement.scrollHeight - 2;
      // Anchor jumps honor scroll-margin-top, which remains larger than the
      // compact header. Keep the destination active after that header shrinks.
      const anchorOffset = headings.length ? parseFloat(getComputedStyle(headings[0].el).scrollMarginTop) || 0 : 0;
      const readingLine = Math.max(headerBottom + 28, anchorOffset + 1);
      setActive(activeContentsId(headings.map((h) => ({ id: h.id, top: h.el.getBoundingClientRect().top })), readingLine, atEnd));
    };
    const schedule = () => { if (!frame) frame = requestAnimationFrame(update); };
    const resize = new ResizeObserver(schedule);
    resize.observe(doc); // images, expanding cards, and responsive reflow can move headings
    if (header) resize.observe(header);
    window.addEventListener('scroll', schedule, { passive: true });
    window.addEventListener('resize', schedule);
    update();
    return () => {
      cancelAnimationFrame(frame);
      resize.disconnect();
      window.removeEventListener('scroll', schedule);
      window.removeEventListener('resize', schedule);
    };
  }, [entries, root]);

  // Keep the current entry visible within the TOC, without scrolling the document.
  useEffect(() => {
    const nav = navRef.current;
    const link = nav?.querySelector<HTMLElement>('a[aria-current="location"]');
    if (!nav || !link) return;
    const box = nav.getBoundingClientRect(), item = link.getBoundingClientRect();
    if (item.top < box.top + 8) nav.scrollTop += item.top - box.top - 8;
    else if (item.bottom > box.bottom - 8) nav.scrollTop += item.bottom - box.bottom + 8;
  }, [active]);

  return (
    <nav className="ip-toc" aria-label="Table of contents" ref={navRef}>
      <div className="ip-toc-title">Contents</div>
      <ol>
        {entries.map((h) => (
          <li key={h.id} className={h.level > baseLevel ? 'ip-toc-subsection' : undefined}>
            <a href={`#${encodeURIComponent(h.id)}`} aria-current={active === h.id ? 'location' : undefined}
              onClick={(e) => {
                if (e.button || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || !root.current) return;
                if (jumpToAnchor(e.currentTarget.getAttribute('href')!, root.current)) e.preventDefault();
              }}>
              {h.title}
            </a>
          </li>
        ))}
      </ol>
    </nav>
  );
}
