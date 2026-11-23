import type { Platform } from "../api";

export interface PlatformInfo {
  id: Platform;
  label: string;
  /** Short monogram drawn inside the platform tile. */
  mark: string;
  bg: string;
  fg: string;
  group: "browser" | "server" | "mobile" | "other";
}

export const PLATFORMS: PlatformInfo[] = [
  { id: "javascript", label: "JavaScript", mark: "JS", bg: "#F7DF1E", fg: "#1A1A1A", group: "browser" },
  { id: "react", label: "React", mark: "Re", bg: "#20232A", fg: "#61DAFB", group: "browser" },
  { id: "nextjs", label: "Next.js", mark: "N", bg: "#000000", fg: "#FFFFFF", group: "browser" },
  { id: "vue", label: "Vue", mark: "V", bg: "#42B883", fg: "#213547", group: "browser" },
  { id: "angular", label: "Angular", mark: "A", bg: "#DD0031", fg: "#FFFFFF", group: "browser" },
  { id: "node", label: "Node.js", mark: "No", bg: "#3C873A", fg: "#FFFFFF", group: "server" },
  { id: "express", label: "Express", mark: "Ex", bg: "#2A2A2A", fg: "#FFFFFF", group: "server" },
  { id: "python", label: "Python", mark: "Py", bg: "#3776AB", fg: "#FFD43B", group: "server" },
  { id: "django", label: "Django", mark: "Dj", bg: "#0C4B33", fg: "#FFFFFF", group: "server" },
  { id: "flask", label: "Flask", mark: "Fl", bg: "#1F1F1F", fg: "#E5E5E5", group: "server" },
  { id: "fastapi", label: "FastAPI", mark: "FA", bg: "#009688", fg: "#FFFFFF", group: "server" },
  { id: "php", label: "PHP", mark: "php", bg: "#777BB4", fg: "#FFFFFF", group: "server" },
  { id: "laravel", label: "Laravel", mark: "L", bg: "#FF2D20", fg: "#FFFFFF", group: "server" },
  { id: "java", label: "Java", mark: "Jv", bg: "#E76F00", fg: "#FFFFFF", group: "server" },
  { id: "spring", label: "Spring Boot", mark: "Sp", bg: "#6DB33F", fg: "#FFFFFF", group: "server" },
  { id: "dotnet", label: ".NET", mark: ".N", bg: "#512BD4", fg: "#FFFFFF", group: "server" },
  { id: "go", label: "Go", mark: "Go", bg: "#00ADD8", fg: "#FFFFFF", group: "server" },
  { id: "ruby", label: "Ruby / Rails", mark: "Rb", bg: "#CC342D", fg: "#FFFFFF", group: "server" },
  { id: "react-native", label: "React Native", mark: "RN", bg: "#20232A", fg: "#61DAFB", group: "mobile" },
  { id: "flutter", label: "Flutter", mark: "Fl", bg: "#02569B", fg: "#54C5F8", group: "mobile" },
  { id: "android", label: "Android", mark: "An", bg: "#3DDC84", fg: "#073042", group: "mobile" },
  { id: "apple", label: "iOS / macOS", mark: "iOS", bg: "#E5E5E5", fg: "#111111", group: "mobile" },
  { id: "other", label: "Otra plataforma", mark: "?", bg: "#4A4A4A", fg: "#FAFAFA", group: "other" },
];

export const PLATFORM_GROUPS: { id: PlatformInfo["group"]; label: string }[] = [
  { id: "browser", label: "Navegador" },
  { id: "server", label: "Servidor" },
  { id: "mobile", label: "Móvil" },
  { id: "other", label: "Otros" },
];

const byId = new Map(PLATFORMS.map((p) => [p.id as string, p]));

export function platformInfo(id: string | null | undefined): PlatformInfo {
  return byId.get(id ?? "") ?? byId.get("other")!;
}
