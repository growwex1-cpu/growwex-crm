/* Live preview only: the server recalculates every amount when saving. */
(function () {
  "use strict";
  var form = document.querySelector("[data-invoice]");
  if (!form) return;
  var list = form.querySelector("[data-items]"), total = form.querySelector("#id_items-TOTAL_FORMS");
  var fmt = new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR" });
  function num(row, name) { var el = row.querySelector("[name$='-" + name + "']"); return el ? parseFloat(el.value) || 0 : 0; }
  function recalc() {
    var sub = 0, disc = 0;
    list.querySelectorAll("[data-item]").forEach(function (row) {
      var del = row.querySelector("[data-delete]"), gross = Math.round(num(row, "quantity") * num(row, "unit_price") * 100) / 100, d = num(row, "discount");
      row.classList.toggle("is-removed", !!(del && del.checked));
      if (del && del.checked) return;
      sub += gross; disc += d;
      row.querySelector("[data-line]").textContent = fmt.format(gross - d);
    });
    var tax = Math.round((sub - disc) * (parseFloat(form.dataset.tax) || 0)) / 100;
    form.querySelector("[data-sub]").textContent = fmt.format(sub);
    form.querySelector("[data-disc]").textContent = fmt.format(disc);
    form.querySelector("[data-taxv]").textContent = fmt.format(tax);
    form.querySelector("[data-total]").textContent = fmt.format(sub - disc + tax);
  }
  form.querySelector("[data-add]").addEventListener("click", function () {
    var i = parseInt(total.value, 10);
    if (i >= 50) return;
    list.insertAdjacentHTML("beforeend", form.querySelector("[data-empty]").innerHTML.replace(/__prefix__/g, i));
    total.value = i + 1;
    recalc();
  });
  form.addEventListener("input", recalc);
  form.addEventListener("change", recalc);
  var sent = false;
  form.addEventListener("submit", function (e) { if (sent) e.preventDefault(); sent = true; });
  recalc();
}());
