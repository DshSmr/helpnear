// District maps.
//
// A map element carries its districts as JSON in data-districts:
//   [{"key": "Helsinki/Vuosaari", "town": "Helsinki", "district": "Vuosaari",
//     "label": "Vuosaari", "lat": 60.2, "lon": 25.1, "count": 3}]
// Only district centres reach the browser, never an address.
//
// Every district is a point on the map. A click anywhere on the map selects
// the nearest district, so the user doesn't have to hit the point exactly.
// The selected district gets a shaded circle: an approximate area, not a spot.
//
// Two kinds of map use this file:
//   #district-map    (Nearby): the selected district's requests are shown,
//                    the others hidden. Select it again, or Esc, to show all.
//   #district-picker (Ask for help): the selection fills in the town and
//                    district fields, and the fields move the selection.

(function () {
  "use strict";

  if (typeof L === "undefined") {
    return;
  }

  const ACTION = "#264FAD";
  const AREA_RADIUS_METRES = 700;
  // Names are shown on every point from this zoom level on. Further out the
  // map shows dots, and a name appears on hover and on the chosen district.
  const LABEL_ZOOM = 14;

  function plural(count, word) {
    return count + " " + word + (count === 1 ? "" : "s");
  }

  function announce(text) {
    const status = document.getElementById("map-status");
    if (status) {
      status.textContent = text;
    }
  }

  function pointRadius(district) {
    return (district.count || 0) > 0 ? 9 : 6;
  }

  // A map with OpenStreetMap tiles (no API key) and one point per district.
  // onSelect(key) runs when a point or any place on the map is chosen.
  function districtMap(element, districts, onSelect) {
    const map = L.map(element, { scrollWheelZoom: true, zoomControl: true });
    L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
      maxZoom: 18,
      attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>',
    }).addTo(map);

    const points = new Map();
    districts.forEach(function (d) {
      const busy = (d.count || 0) > 0;
      const point = L.circleMarker([d.lat, d.lon], {
        radius: pointRadius(d),
        color: ACTION,
        weight: 2,
        fillColor: busy ? ACTION : "#FFFFFF",
        fillOpacity: 1,
        bubblingMouseEvents: false,
      }).addTo(map);
      point.bindTooltip(busy ? d.label + " (" + d.count + ")" : d.label, {
        permanent: true,
        direction: "top",
        offset: [0, -8],
        className: "map-label" + (busy ? " has-requests" : ""),
      });
      point.on("click", function () { onSelect(d.key); });
      point.on("mouseover", function () {
        point.getTooltip().getElement().classList.add("is-hovered");
        // A hidden name has no size yet, so place it again now it is visible.
        point.getTooltip().update();
      });
      point.on("mouseout", function () { point.getTooltip().getElement().classList.remove("is-hovered"); });
      points.set(d.key, { point: point, district: d });
    });

    // A click on the map itself picks the closest district.
    map.on("click", function (event) {
      let best = null;
      let bestDistance = Infinity;
      points.forEach(function (entry, key) {
        const distance = event.latlng.distanceTo(entry.point.getLatLng());
        if (distance < bestDistance) {
          bestDistance = distance;
          best = key;
        }
      });
      if (best) {
        onSelect(best);
      }
    });

    function updateLabels() {
      element.classList.toggle("is-zoomed-out", map.getZoom() < LABEL_ZOOM);
      points.forEach(function (entry) { entry.point.getTooltip().update(); });
    }
    map.on("zoomend", updateLabels);

    const area = L.circle([0, 0], {
      radius: AREA_RADIUS_METRES, color: ACTION, weight: 1, fillColor: ACTION, fillOpacity: 0.12,
      interactive: false,
    });
    let selectedKey = null;

    function show(key) {
      if (selectedKey && points.has(selectedKey)) {
        const old = points.get(selectedKey);
        old.point.getTooltip().getElement().classList.remove("is-selected");
        old.point.setStyle({ radius: pointRadius(old.district) });
      }
      selectedKey = key && points.has(key) ? key : null;
      if (!selectedKey) {
        area.remove();
        return;
      }
      const entry = points.get(selectedKey);
      entry.point.getTooltip().getElement().classList.add("is-selected");
      entry.point.getTooltip().update();
      entry.point.setStyle({ radius: 11 }).bringToFront();
      area.setLatLng(entry.point.getLatLng()).addTo(map);
      if (!map.getBounds().pad(-0.1).contains(entry.point.getLatLng())) {
        map.panTo(entry.point.getLatLng());
      }
    }

    function fit(list, options) {
      if (list.length) {
        map.fitBounds(L.latLngBounds(list.map(function (d) { return [d.lat, d.lon]; })), options);
      } else {
        map.setView([62.5, 25.5], 5);
      }
      updateLabels();
    }

    return { map: map, points: points, show: show, fit: fit };
  }

  // ---------------------------------------------------------------- Nearby

  function requestMap(element) {
    const districts = JSON.parse(element.dataset.districts || "[]");
    const cards = Array.from(document.querySelectorAll("[data-district]"));
    const note = document.getElementById("district-filter");
    const select = document.getElementById("district-select");
    let selectedKey = null;

    const view = districtMap(element, districts, function (key) {
      choose(key === selectedKey ? null : key);
    });

    function choose(key) {
      selectedKey = key;
      view.show(key);
      if (select) {
        select.value = key || "";
      }
      cards.forEach(function (card) {
        const match = card.dataset.district === key;
        card.classList.toggle("is-highlighted", key !== null && match);
        card.hidden = key !== null && !match;
      });
      if (!key) {
        if (note) {
          note.hidden = true;
        }
        announce("Showing requests in all districts.");
        return;
      }
      const d = view.points.get(key).district;
      const text = d.count ? plural(d.count, "request") : "No requests";
      if (note) {
        note.hidden = false;
        note.querySelector("[data-count]").textContent = text;
        note.querySelector("[data-name]").textContent = d.label;
      }
      announce(text + " in " + d.label + ".");
    }

    if (select) {
      select.addEventListener("change", function () { choose(select.value || null); });
    }
    const clear = document.getElementById("district-clear");
    if (clear) {
      clear.addEventListener("click", function () { choose(null); });
    }
    document.addEventListener("keydown", function (event) {
      if (event.key === "Escape" && selectedKey) {
        choose(null);
      }
    });

    // Hovering a request card points out its district.
    cards.forEach(function (card) {
      const entry = view.points.get(card.dataset.district);
      if (!entry) {
        return;
      }
      ["mouseenter", "focusin"].forEach(function (name) {
        card.addEventListener(name, function () { entry.point.setStyle({ fillColor: "#E6ECFA" }); });
      });
      ["mouseleave", "focusout"].forEach(function (name) {
        card.addEventListener(name, function () {
          entry.point.setStyle({ fillColor: (entry.district.count || 0) > 0 ? ACTION : "#FFFFFF" });
        });
      });
    });

    // Open on the districts that have requests.
    const busy = districts.filter(function (d) { return d.count > 0; });
    view.fit(busy.length ? busy : districts,
             { paddingTopLeft: [40, 110], paddingBottomRight: [40, 40], maxZoom: 14 });
  }

  // ---------------------------------------------------------------- Ask for help

  function pickerMap(element) {
    const districts = JSON.parse(element.dataset.districts || "[]");
    const town = document.getElementById("municipality");
    const district = document.getElementById("district");

    const view = districtMap(element, districts, function (key) {
      const chosen = view.points.get(key).district;
      if (town.value !== chosen.town) {
        town.value = chosen.town;
        // Refills the district list for the new town.
        town.dispatchEvent(new Event("change"));
      }
      district.value = chosen.district;
      view.show(key);
      announce(chosen.label + ", " + chosen.town + " chosen.");
    });

    function fitTown() {
      view.fit(districts.filter(function (d) { return d.town === town.value; }),
               { padding: [30, 30], maxZoom: 13 });
    }

    town.addEventListener("change", function () {
      fitTown();
      view.show(town.value + "/" + district.value);
    });
    district.addEventListener("change", function () {
      view.show(town.value + "/" + district.value);
    });

    fitTown();
    view.show(town.value + "/" + district.value);
  }

  const nearby = document.getElementById("district-map");
  if (nearby) {
    requestMap(nearby);
  }
  const picker = document.getElementById("district-picker");
  if (picker) {
    pickerMap(picker);
  }
})();
