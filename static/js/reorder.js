// Drag to reorder the items of a short vertical list with the mouse (deal legs on the board and in the
// movement panel, and the rows of a day on the board). Nothing moves until the mouse has travelled a few pixels, so a plain click stays a click.

/**
 * root: an element that contains the lists (listened on once; the items may be redrawn freely).
 * item: selector of one draggable item; its siblings matching the same selector are the list.
 * handle: selector of the part of an item that starts a drag (default: the whole item).
 * order(ids, itemEl): called with the items' data-id values in their new order, only when it changed.
 * busy(flag): told when a drag starts and ends (so a redraw can wait).
 * group(itemEl): when given, an item is only reordered among the siblings with the same group (the rows of one day).
 * fromButtons: a drag may start on a button inside the handle; a plain click still presses the button.
 */
export function wireReorder(root, { item, handle = item, order, busy = () => {}, group = null, fromButtons = false }) {
  root.addEventListener('pointerdown', (e) => {
    const grip = e.button === 0 && e.target.closest(handle);
    const el = grip && grip.closest(item);
    const onButton = !!e.target.closest('button');
    if (!el || !root.contains(el) || e.target.closest('input, select, textarea, a') || (onButton && !fromButtons)) return;
    const items = [...el.parentElement.children].filter((x) => x.matches(item) && (!group || group(x) === group(el)));
    if (items.length < 2) return;
    const from = items.indexOf(el);
    const startY = e.clientY;
    let to = from;
    let dragging = false;

    const mark = () => {
      for (const x of items) x.classList.remove('drop-before', 'drop-after');
      if (to === from) return;
      const others = items.filter((x) => x !== el);
      if (to < others.length) others[to].classList.add('drop-before');
      else others[others.length - 1].classList.add('drop-after');
    };
    const move = (ev) => {
      if (!dragging) {
        if (Math.abs(ev.clientY - startY) < 5) return;
        dragging = true;
        el.classList.add('dragging');
        document.body.classList.add('reordering');
        getSelection()?.removeAllRanges();
        busy(true);
      }
      // the new place: after every other item whose middle is above the pointer
      to = items.filter((x) => x !== el).filter((x) => {
        const r = x.getBoundingClientRect();
        return ev.clientY > r.top + r.height / 2;
      }).length;
      mark();
    };
    const finish = (apply) => {
      window.removeEventListener('pointermove', move);
      window.removeEventListener('pointerup', up);
      window.removeEventListener('pointercancel', cancel);
      window.removeEventListener('keydown', key, true);
      if (!dragging) return;
      if (onButton) { // the button the drag started on is not pressed by letting go over it
        const swallow = (ev) => { ev.preventDefault(); ev.stopPropagation(); };
        window.addEventListener('click', swallow, true);
        setTimeout(() => window.removeEventListener('click', swallow, true), 0);
      }
      for (const x of items) x.classList.remove('drop-before', 'drop-after', 'dragging');
      document.body.classList.remove('reordering');
      busy(false);
      if (!apply || to === from) return;
      const moved = items.filter((x) => x !== el);
      moved.splice(to, 0, el);
      order(moved.map((x) => x.dataset.id), el);
    };
    const up = () => finish(true);
    const cancel = () => finish(false);
    const key = (ev) => { if (ev.key === 'Escape' && dragging) { ev.preventDefault(); ev.stopPropagation(); finish(false); } };
    window.addEventListener('pointermove', move);
    window.addEventListener('pointerup', up);
    window.addEventListener('pointercancel', cancel);
    window.addEventListener('keydown', key, true);
  });
}
