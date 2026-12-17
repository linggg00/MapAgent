const { point } = require("./navigation");

function pin(id, position, title, number) {
  const start = id === 1;
  const marker = {
    ...position, id, title, width: 32, height: 32,
    iconPath: start ? "/assets/origin-pin.png" : "/assets/place-pin.png",
    callout: {
      content: title, display: "BYCLICK", padding: 6, borderRadius: 6,
      bgColor: "#ffffff", color: "#17363b", fontSize: 13,
    },
  };
  if (number) {
    marker.label = {
      content: String(number), color: "#ffffff", bgColor: "#ae401c", borderRadius: 6,
      fontSize: 12, padding: 3, anchorX: 8, anchorY: -38,
    };
  }
  return marker;
}

function pinsFor({ coord, origin, options, route }) {
  const start = point(coord);
  const pins = start ? [pin(1, start, origin || "出发地")] : [];
  if (route) {
    route.stops.forEach(({ longitude, latitude, name }, i) => {
      pins.push(pin(i + 2, { longitude, latitude }, name, route.stops.length > 1 ? i + 1 : 0));
    });
  } else {
    options.forEach((item, i) => {
      const position = point(item.location);
      if (position) pins.push(pin(100 + i, position, item.name, i + 1));
    });
  }
  return pins;
}

// Include bends in the route, not just its endpoints. Only send the corners
// across the native map bridge, and give a single pin a neighborhood viewport.
function boundsFor(pins, route) {
  let west = 180, east = -180, north = -90, south = 90;
  function add({ longitude, latitude }) {
    west = Math.min(west, longitude);
    east = Math.max(east, longitude);
    north = Math.max(north, latitude);
    south = Math.min(south, latitude);
  }
  pins.forEach(add);
  if (route) route.lines.forEach(line => line.points.forEach(add));
  return [
    { longitude: Math.max(-180, west - 0.001), latitude: Math.max(-90, south - 0.001) },
    { longitude: Math.min(180, east + 0.001), latitude: Math.min(90, north + 0.001) },
  ];
}

module.exports = { pinsFor, boundsFor };
