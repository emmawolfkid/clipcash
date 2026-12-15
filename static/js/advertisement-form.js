"use strict";
document.querySelectorAll("[data-ad-form]").forEach(form => {
  const type = form.querySelector("[name=media_type]");
  const placement = form.querySelector("[name=placement]");
  function show(name, visible) {
    const box = form.querySelector(`[data-ad-field="${name}"]`);
    if (!box) return;
    box.hidden = !visible;
    box.querySelectorAll("input,select,textarea").forEach(input => { input.disabled = !visible; });
  }
  function update() {
    const picture = type.value === "PICTURE";
    show("picture", picture); show("video", !picture); show("display_seconds", picture);
    show("skip_after_seconds", !picture); show("midroll_after_seconds", placement.value === "MID_ROLL");
    const banner = placement.querySelector('option[value="BANNER"]');
    banner.disabled = !picture;
    if (!picture && placement.value === "BANNER") placement.value = "PRE_ROLL";
  }
  type.addEventListener("change", update); placement.addEventListener("change", update); update();
});
