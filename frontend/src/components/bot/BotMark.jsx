import avatar from "../../assets/bot-avatar.jpg";

// The bot's picture: a real robot photo (Pexels, free licence) in a glowing ring. The blue eye light is shifted to
// red to match the theme; when the bot is stopped the photo goes grey and dim.
export default function BotMark({ on, size = 200 }) {
  return (
    <div style={{ width: size, height: size }}
      className={`relative flex-none rounded-full overflow-hidden border-[3px] transition-all duration-500 ${on ? "border-red-500" : "border-red-900"}`}>
      <img src={avatar} alt="GoldSync Bot" draggable={false}
        className="w-full h-full object-cover transition-all duration-500"
        style={{ filter: on ? "hue-rotate(155deg) saturate(2.2) brightness(1.05) contrast(1.1)" : "grayscale(1) brightness(0.55)" }} />
      <div className="absolute inset-0 rounded-full bg-gradient-to-t from-red-950/70 via-transparent to-red-900/20 pointer-events-none" />
      <div className="absolute inset-0 rounded-full shadow-[inset_0_0_30px_rgba(0,0,0,0.85)] pointer-events-none" />
    </div>
  );
}
