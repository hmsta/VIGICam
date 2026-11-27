/* Compatibility entry point for early review-card configurations. */
import {VigiRecordingsCard} from "./vigicam-recordings.js?v=0.8.0b1";
if (!customElements.get("vigicam-review-card")) {
  customElements.define("vigicam-review-card", class extends VigiRecordingsCard {});
}
