# Folio 5.0 · Design and interaction

## Direction

Folio uses an animated reading desk as its central visual idea. The homepage places one search next to a composition of three real catalogue books. The catalogue becomes an index for comparing results, and the reader account becomes an agenda for current books and dates. Each page has a different job and composition within one visual system.

The default canvas is neutral smoked ink (`#171717`). Warm ivory text (`#eee9de`), muted secondary text and a terracotta accent (`#dca785`) provide hierarchy. Borders are thin separators rather than frames around every item. The optional light palette uses warm paper instead of pure white. Both preferences persist in the browser.

DM Sans carries navigation, interface text and major headings. Playfair Display is limited to the wordmark, the homepage's second headline line and book-oriented fallback covers. Fonts are local, include their license notices and do not depend on a font CDN. Armenian uses a local fallback font with its own layout adjustments.

## Page hierarchy

- **Home:** one immediately usable search, two direct scope links, a selectable book composition, one local shelf and a short account guide. The visual books are actual inventory records. When the collection has fewer than three books, the scene uses only the available records.
- **Catalogue:** a search toolbar, three scopes, disclosed filters and result rows. A grid remains available and the selected view persists. Availability belongs to the record, while Reserve and Open online retain their different meanings.
- **Book inspector:** a right-side panel on desktop and a bottom sheet at 700px and below. The result remains behind the panel. Escape, close and browser Back return to that context. Direct book URLs remain usable.
- **My library:** compact section navigation and totals, then actionable loans/holds. Dates, overdue state and pickup actions have more weight than settings. Profile has a main form with concise supporting information.
- **Staff and authentication:** the same typography and neutral surfaces; staff records use rules and aligned information rather than repeated dashboard cards. Native forms, validation and permissions remain intact.

## Motion vocabulary

| Trigger | Movement | Purpose |
| --- | --- | --- |
| Initial heading | Two semantic line reveals, 450ms with 60ms stagger | Establishes visual hierarchy without an introduction screen. |
| Homepage entry | Book composition settles over 780ms | Introduces the physical-book motif. Search is already usable. |
| Select another cover | Covers exchange front/side positions over 700ms; caption changes over 340ms | Keeps the selected title and cover connected. |
| Fine pointer over the book scene | Small local cover tilt | Gives depth without moving controls or following the cursor elsewhere. |
| Open a book | Inspector slides in over 360ms; a matching cover travels to its destination | Preserves the relationship between a result and its detail. |
| Close inspector | 210ms exit | Returns to the browsing context. |
| Reveal a later section or new result | One-time, short transform/opacity entry | Supports page rhythm and feedback for new results. |
| Save/reserve/filter | Small confirmation/expansion response | Communicates the actual state change. |

Durations are implementation values, not performance or usability scores. The shared cover is a temporary, inert visual clone; it never duplicates a form or an interactive target. Its cleanup restores the destination after normal completion, interrupted navigation, repeated opening, closing or a preference change.

There is no automatic book rotation. Selecting a side cover brings it forward. Activating the selected cover or title opens its inspector. Previous/next controls work with touch, mouse and keyboard; arrows, Home and End also select books while a cover has focus. The search stays in a stationary position.

Reduced-motion mode removes nonessential motion and shows the settled content. The page remains readable before JavaScript runs. Without JavaScript, the main search, direct book links and forms continue to work; the optional animated scene remains static. Native scrolling is retained. No canvas engine, React dependency, animation library or frontend build step was introduced.

## Reference study

These were the user's references, reviewed on 11 December 2026. They informed the composition and motion vocabulary; third-party code, branding and animation assets were not copied.

- [Colorlib — animation website examples](https://colorlib.com/wp/animation-websites/): a clear focal subject, typography with room around it, and motion supporting a page's message. Folio applies this to one actual book scene and avoids a blocking introduction.
- [FreeFrontend — CSS animation examples](https://freefrontend.com/css-animations/): layered paper, depth and coordinated state changes suggested a book-object interaction. Folio implements its own small scene using CSS perspective and native JavaScript.
- [SVGator — website animation examples](https://www.svgator.com/blog/website-animation-examples-and-effects/): faux 3D, interface feedback, hero animation and reveal effects are treated as separate techniques. Folio combines a limited set around the same book metaphor.

Implementation references: [Web Animations API](https://developer.mozilla.org/en-US/docs/Web/API/Web_Animations_API/Using_the_Web_Animations_API), [prefers-reduced-motion](https://developer.mozilla.org/en-US/docs/Web/CSS/@media/prefers-reduced-motion), and [IntersectionObserver](https://developer.mozilla.org/en-US/docs/Web/API/IntersectionObserver).

## Code map

- `core/static/core/global.css`: tokens, typography, navigation, controls, cards, inspector, account, authentication and supporting pages.
- `core/static/core/home.css` and `home-desk.js`: book composition, selection, keyboard behavior, pointer tilt and motion preferences.
- `core/static/core/explore.css` and `explore-catalog.js`: result presentation, view preference and the existing asynchronous search state.
- `core/static/core/motion.js`: shared motion API, observer, disclosures, theme preference and cover lifecycle.
- `core/static/core/book-preview.js`: existing preview/history, save, reservation and request behavior.

The design does not replace the circulation rules or treat external records as local copies. Current acceptance evidence and limitations are in [VERIFICATION.md](VERIFICATION.md).
