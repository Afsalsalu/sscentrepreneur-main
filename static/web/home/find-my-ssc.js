(function () {
  "use strict";

  var mapElement = document.getElementById("map");
  var stateSelect = document.getElementById("stateSelect");
  var districtSelect = document.getElementById("districtSelect");
  var resetButton = document.getElementById("resetButton");
  var usersElement = document.getElementById("find-ssc-users");

  if (!mapElement || !stateSelect || !districtSelect || !resetButton || !usersElement || typeof L === "undefined") {
    return;
  }

  var map = L.map(mapElement).setView([23.5937, 78.9629], 4);
  var indiaGeoJSONData;

  L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
    attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors'
  }).addTo(map);

  var users = JSON.parse(usersElement.textContent || "[]");

  users.forEach(function (user) {
    L.marker([user.location_lat, user.location_lon]).addTo(map)
      .bindPopup("<h3>User ID: " + user.id + "</h3><p>Owner: " + user.owner + "</p>");
  });

  function removeGeoJSONLayers() {
    map.eachLayer(function (layer) {
      if (layer instanceof L.GeoJSON) {
        map.removeLayer(layer);
      }
    });
  }

  function populateStateDropdown(data) {
    var states = [];

    data.features.forEach(function (feature) {
      var stateName = feature.properties.st_nm;
      if (stateName && states.indexOf(stateName) === -1) {
        states.push(stateName);
        var option = document.createElement("option");
        option.value = stateName;
        option.textContent = stateName;
        stateSelect.appendChild(option);
      }
    });
  }

  function populateDistrictDropdown(stateData) {
    districtSelect.innerHTML = '<option value="">Select District</option>';

    var districts = [];
    stateData.forEach(function (feature) {
      var districtName = feature.properties.district;
      if (districtName && districts.indexOf(districtName) === -1) {
        districts.push(districtName);
        var option = document.createElement("option");
        option.value = districtName;
        option.textContent = districtName;
        districtSelect.appendChild(option);
      }
    });
  }

  function resetMap() {
    removeGeoJSONLayers();
    map.setView([20.5937, 78.9629], 5);
  }

  function showStateDistrictsOnMap(stateName) {
    removeGeoJSONLayers();

    var selectedState = indiaGeoJSONData.features.filter(function (feature) {
      return feature.properties.st_nm === stateName;
    });

    selectedState.forEach(function (feature) {
      var stateLayer = L.geoJSON(feature).addTo(map);
      map.fitBounds(stateLayer.getBounds());
    });

    populateDistrictDropdown(selectedState);
  }

  function showDistrictOnMap(districtName) {
    removeGeoJSONLayers();

    var selectedDistrict = indiaGeoJSONData.features.filter(function (feature) {
      return feature.properties.district === districtName;
    });

    selectedDistrict.forEach(function (feature) {
      var districtLayer = L.geoJSON(feature, {
        style: function () {
          return {
            color: "#0d2e59",
            weight: 2,
            fillOpacity: 0.1,
            fillColor: "#f97316"
          };
        }
      }).addTo(map);

      map.fitBounds(districtLayer.getBounds());
    });
  }

  stateSelect.addEventListener("change", function () {
    if (this.value) {
      showStateDistrictsOnMap(this.value);
    } else {
      resetMap();
    }
  });

  districtSelect.addEventListener("change", function () {
    if (this.value) {
      showDistrictOnMap(this.value);
    }
  });

  resetButton.addEventListener("click", resetMap);

  fetch("https://raw.githubusercontent.com/udit-001/india-maps-data/main/geojson/india.geojson")
    .then(function (response) {
      if (!response.ok) {
        throw new Error("Unable to load map boundaries");
      }
      return response.json();
    })
    .then(function (data) {
      indiaGeoJSONData = data;
      L.geoJSON(data, {
        onEachFeature: function (feature, layer) {
          layer.bindPopup("<h3 class=\"popup-title\">" + feature.properties.district + "</h3><p>" + feature.properties.st_nm + "</p>");
        }
      }).addTo(map);
      populateStateDropdown(data);
    })
    .catch(function (error) {
      console.error("Find My SSC boundaries failed to load:", error);
    });
}());
