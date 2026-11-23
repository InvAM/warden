import { renderButton } from "./ui/button.js";

export function handleClick(user) {
  const label = renderButton(user);
  return label.toUpperCase();
}

export function run() {
  return handleClick(null);
}

export function runVendor() {
  return handleClick({ id: 7 });
}
