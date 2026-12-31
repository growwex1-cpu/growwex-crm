/* Phones: keep the search box, fold the other filters behind one button so the list is visible first. */
(function () {
  "use strict";
  document.querySelectorAll(".page form .filter-grid").forEach(function (grid, i) {
    var form = grid.closest("form");
    if (form.querySelector(".filter-toggle")) return;       /* one button per form: "More filters" has its own grid */
    var active = 0;
    new URLSearchParams(window.location.search).forEach(function (value, key) {
      var el = form.elements[key];
      if (key !== "q" && value && el && el.type !== "hidden") active += 1;
    });
    var button = document.createElement("button");
    button.type = "button";
    button.className = "btn-secondary filter-toggle";
    grid.id = grid.id || "filterGrid" + i;
    button.setAttribute("aria-controls", grid.id);
    function set(open) {
      form.classList.toggle("filters-closed", !open);
      button.setAttribute("aria-expanded", open ? "true" : "false");
      button.textContent = (open ? "Hide filters" : "Filters") + (active ? " (" + active + ")" : "");
    }
    button.addEventListener("click", function () { set(form.classList.contains("filters-closed")); });
    grid.parentNode.insertBefore(button, grid);
    set(active > 0);
  });
}());
