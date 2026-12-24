/**
 * For the parts of the page that are fetched on their own: most tabs, and the
 * classic map. If one cannot be fetched (a dropped connection, or a page left
 * open while the site was updated), React would blank the whole page. lazyPart
 * asks a second time; LoadGuard then keeps everything else working and offers
 * to reload. It catches errors while drawing its children in the same way.
 */
import { Component, lazy } from "react";
import { t } from "../i18n.js";

const RETRY_MS = 1200;

/** React.lazy, but a failed download is tried once more before it counts. */
export function lazyPart(load) {
  return lazy(() => load().catch(() => (
    new Promise((resolve) => setTimeout(resolve, RETRY_MS)).then(load)
  )));
}

/**
 * onFail(error): called once when the children fail. fallback: what to show
 * instead of them; by default a note with a button that reloads the page.
 */
export class LoadGuard extends Component {
  constructor(props) {
    super(props);
    this.state = { failed: false };
  }

  static getDerivedStateFromError() {
    return { failed: true };
  }

  componentDidCatch(error) {
    console.error("Part of the page failed:", error?.message);
    this.props.onFail?.(error);
  }

  render() {
    const { children, fallback, lang } = this.props;
    if (!this.state.failed) return children;
    if (fallback !== undefined) return fallback;
    return (
      <div className="load-failed" role="alert">
        <p>{t(lang, "part_failed")}</p>
        <button type="button" onClick={() => window.location.reload()}>{t(lang, "part_reload")}</button>
      </div>
    );
  }
}
