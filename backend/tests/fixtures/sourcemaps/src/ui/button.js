import { formatUser } from "tiny-format";

export function renderButton(user) {
  if (!user) {
    throw new TypeError("Usuario no definido");
  }
  return "<button>" + formatUser(user) + "</button>";
}
