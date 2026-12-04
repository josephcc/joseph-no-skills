import Foundation

/// Where the script should be scrolled to — the top of the viewport, in the script's own
/// coordinates.
///
/// The line being said normally sits on the **reading line**, a third of the way down, so the
/// lines after it are already in view by the time you reach them. That breaks down when a long
/// `▸` action block sits between it and the next line to say: the block fills the rest of the
/// screen and the words to say next end up below the fold, which is exactly when you need them.
///
/// So when the next line to say would fall off the bottom, the script rolls further — far enough
/// to bring it in — but never so far that the line being said leaves the top of the screen. If
/// the block is taller than the screen, keeping your place wins and the next line stays off.
///
/// - Parameters:
///   - progress: how much of the current line has been said, 0...1, so it rolls through the
///     reading line rather than jumping a line at a time.
///   - nextBottom: the bottom of the next line to say, or nil when there isn't one.
///   - headroom: how far below the top edge the line being said may be pushed, as a share of the
///     viewport, when pulling the next line in.
///   - tail: breathing room left under the next line when it is pulled in, likewise a share.
public func scriptScrollTop(
  currentTop: Double,
  currentHeight: Double,
  progress: Double,
  nextBottom: Double?,
  viewport: Double,
  readingLine: Double = 0.32,
  headroom: Double = 0.08,
  tail: Double = 0.04
) -> Double {
  let base = currentTop + progress * currentHeight - viewport * readingLine
  guard let nextBottom, nextBottom > base + viewport else { return max(0, base) }
  // Far enough that the next line clears the bottom edge, with a little room under it...
  let pulled = nextBottom + viewport * tail - viewport
  // ...but not past the point where the line being said would scroll off the top.
  let limit = currentTop - viewport * headroom
  return max(0, max(base, min(pulled, limit)))
}
