import { useEffect, useState } from "react";
import { mobileMediaQuery } from "../tokens";

export default function useMobileViewport() {
  const [mobile, setMobile] = useState(() => window.matchMedia(mobileMediaQuery).matches);
  useEffect(() => {
    const media = window.matchMedia(mobileMediaQuery);
    const change = () => setMobile(media.matches);
    media.addEventListener("change", change);
    return () => media.removeEventListener("change", change);
  }, []);
  return mobile;
}
