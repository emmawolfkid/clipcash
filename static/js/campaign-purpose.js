"use strict";
const campaignKind = document.getElementById("id_kind");
if (campaignKind) {
  function updateCampaignPurpose() {
    const promotional = campaignKind.value === "PROMOTIONAL";
    ["group-video", "group-demo"].forEach(id => {
      const group = document.getElementById(id)?.closest("section");
      if (!group) return;
      group.hidden = promotional;
      group.querySelectorAll("input,select,textarea").forEach(input => { input.disabled = promotional; });
    });
    // The legacy verified-view limit is retained for campaign compatibility,
    // but promotional advertisements use their own session frequency setting.
    const viewLimit = document.getElementById("id_max_views_per_member")?.closest(".form-field");
    if (viewLimit) viewLimit.hidden = promotional;
  }
  campaignKind.addEventListener("change", updateCampaignPurpose);
  updateCampaignPurpose();
}
