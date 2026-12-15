/* Only custom periods enable custom date controls. Server validation owns dates. */
(function () {
  "use strict";
  const form = document.querySelector(".performance-filters");
  if (!form) return;
  const period = form.querySelector("[name=period]");
  function update() {
    form.querySelectorAll("[name=first], [name=last]").forEach(field => {
      field.disabled = period.value !== "custom";
    });
  }
  period.addEventListener("change", update);
  update();
}());
