// SPDX-License-Identifier: AGPL-3.0-or-later
// static/js/calendar/boardDates.js
//
// The boards' dates on the Calendar (`B2713`): sprints, phases and cards with a
// due date, drawn beside the person's events. They are the boards' and not the
// calendar's, so nothing here is kept in the calendar's cache, moved, edited or
// deleted: a press opens the board, which is where they change.

/** The calendar these stand under in the filter row. */
export const BOARDS_CAL = 'pantheon:boards';
/** How long a range is taken as read before the next look at it asks again. */
export const FRESH_MS = 60000;

function _after(day) {
  return new Date(Date.parse(`${day}T00:00:00Z`) + 86400000).toISOString().slice(0, 10);
}

/** One date from `GET /api/boards/dates` as the calendar draws an event. Its
 *  `dtend` is the day after, as an all-day event's is; `last` is its own. */
export function asEvent(d) {
  return {
    uid: `board:${d.kind}:${d.id}`, board: d.board, ref: d.ref || '', kind: d.kind,
    // Keys and card references are display names, unique only within an owner.
    board_id: d.board_id || '', card_id: d.board_id && d.kind === 'card' ? d.id : '',
    summary: d.title, dtstart: d.from, dtend: _after(d.to), last: d.to, all_day: true,
    calendar: 'Boards', calendar_href: BOARDS_CAL, importance: 'normal',
  };
}

/** Where a press on one goes. */
export function boardHash(ev) {
  const board = ev.board_id || ev.board;
  const card = ev.card_id || ev.ref;
  return `#/boards/${encodeURIComponent(board)}${card ? `/${encodeURIComponent(card)}` : ''}`;
}

/** What has been read, by range. `read(start, end)` answers the dates; a board
 *  that can't be read leaves what was there. */
export function createBoardDates(read, now = () => Date.now()) {
  const pool = new Map();
  const asked = new Map();
  return {
    size: () => pool.size,
    within: (start, end) => [...pool.values()].filter((e) => e.dtstart < end && e.last >= start),
    /** Reads a range unless it was just read; true when what is there changed. */
    async load(start, end, force = false) {
      const key = `${start}|${end}`;
      if (!force && now() - (asked.get(key) ?? -Infinity) < FRESH_MS) return false;
      asked.set(key, now());
      const got = await read(start, end);
      if (!got) return false;
      const was = JSON.stringify(this.within(start, end));
      for (const e of this.within(start, end)) pool.delete(e.uid);
      for (const d of got) pool.set(`board:${d.kind}:${d.id}`, asEvent(d));
      return JSON.stringify(this.within(start, end)) !== was;
    },
  };
}
