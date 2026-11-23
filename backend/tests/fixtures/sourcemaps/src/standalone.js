// Plain script minified with terser (no bundler).
function computeTotal(items) {
  let total = 0;
  for (const item of items) {
    total += priceOf(item);
  }
  return total;
}

function priceOf(item) {
  if (item.price < 0) {
    throw new RangeError("Precio inválido: " + item.price);
  }
  return item.price * item.quantity;
}

globalThis.Standalone = { checkout: () => computeTotal([{ price: 3, quantity: 2 }, { price: -1, quantity: 1 }]) };
