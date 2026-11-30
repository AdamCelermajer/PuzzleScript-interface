import { useEffect } from 'react'

export const DISCARD_PROMPT = 'Discard unsaved changes?'

/** While `dirty`: warn before the tab closes or reloads, and confirm before a link is followed
 *  (the app uses <BrowserRouter>, where react-router's useBlocker is not available).
 *  Not covered: the browser's Back/Forward buttons and navigate() calls in code. */
export function useUnsavedGuard(dirty: boolean) {
  useEffect(() => {
    if (!dirty) return
    // Set when the user already confirmed a link click, so a full-page link does not ask twice.
    let confirmedAt = 0
    const onUnload = (event: BeforeUnloadEvent) => {
      if (Date.now() - confirmedAt > 1000) event.preventDefault()
    }
    const onClick = (event: MouseEvent) => {
      if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return
      const link = event.target instanceof Element ? event.target.closest('a[href]') : null
      if (!(link instanceof HTMLAnchorElement) || link.target === '_blank' || link.hasAttribute('download')) return
      if (link.getAttribute('href')?.startsWith('#')) return
      // Runs in the capture phase, before react-router's Link handler, which skips prevented clicks.
      if (window.confirm(DISCARD_PROMPT)) {
        confirmedAt = Date.now()
      } else {
        event.preventDefault()
        event.stopPropagation()
      }
    }
    window.addEventListener('beforeunload', onUnload)
    document.addEventListener('click', onClick, true)
    return () => {
      window.removeEventListener('beforeunload', onUnload)
      document.removeEventListener('click', onClick, true)
    }
  }, [dirty])
}
