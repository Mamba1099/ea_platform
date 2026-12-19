//+------------------------------------------------------------------+
//|                                                     GoldSync.mq5 |
//|                                      For local/hosted Barchart AI|
//+------------------------------------------------------------------+
#property copyright "Your Trading Project"
#property link      ""
#property version   "1.17"
#property strict

#include <Trade/Trade.mqh>

// --- Inputs ---
input string   API_Key = "";          // Paste EA_API_KEY from the backend's .env file (required)
input string   Server_URL = "http://127.0.0.1:8000/api/ingest"; // Local PC for now

input string   Bulk_URL = "http://127.0.0.1:8000/api/ingest/bulk"; // History backfill endpoint
input int      Backfill_Days = 60;      // Days of history to send on start for M15/M30/H1 (used for the MT5 parity check). 0 = skip all backfill
input int      Backfill_Days_M5 = 365;  // Days of M5 history to send on start. M5 is the source of every chart and backtest; more history = better tests. MT5 sends what it has
input int      Chunk_Size = 1000;       // Bars per request while backfilling (max 2000)
input int      Gap_Check_Minutes = 5;   // Every this many minutes the EA asks the server which M5 candles it is missing (PC, internet or server was down) and sends them from MT5. 0 = off
input int      Gap_Look_Days = 3;       // How many days back the gap check looks (the start-up backfill covers older history)
input string   Signals_URL = "http://127.0.0.1:8000/api/signals/active"; // Signals from the web app
input int      Poll_Seconds = 10;       // How often to check for new signals / report the live candle
input bool     Send_Live_Candle = true; // Also send the still-forming M5 candle so the website shows what MT5 shows
input string   Heartbeat_URL = "http://127.0.0.1:8000/api/bot/heartbeat"; // Bot: account link + order commands
input bool     Allow_Live_Orders = false;   // MASTER SWITCH. false = this EA never sends an order, it only reports
input bool     Allow_Real_Account = false;  // Extra lock: must be true before it may trade a REAL-money account
input long     Magic = 7770001;             // Identifies the bot's orders
input int      Max_Slippage_Points = 50;    // Allowed slippage on market orders
input double   Max_Entry_Drift_R = 0.15;    // Market orders: refuse if price already moved this many R (stop distances) the trade's way, so the fill would be worse than the signal price
input double   Max_Entry_Against_R = 0.50;  // Market orders: refuse if price already moved this many R against the signal (toward the stop)
input double   Max_Spread_R = 0.10;         // Market orders: refuse if the current spread is wider than this many R
input int      Max_Open_Orders = 3;         // Hard cap on open positions + pending orders held by the bot
input color    Level_Color = clrGold;   // Signal level line
input color    Tracked_Color = clrSilver; // Level line and arrow of a TRACKED signal (recorded and simulated, never traded)
input color    Buy_Color = clrLime;     // Arrow colour for buy signals
input color    Sell_Color = clrTomato;  // Arrow colour for sell signals

// --- Globals ---
struct Signal
  {
   int      id;
   bool     is_buy;
   double   level;
   datetime created;   // broker/server time
   bool     tracked;   // recorded and simulated only: the bot never sends an order for it
  };
Signal signals[];
CTrade trade;
string failed_json = "";   // order failures to report on the next heartbeat
datetime last_bar_time = 0;
ENUM_TIMEFRAMES g_tfs[4] = {PERIOD_M5, PERIOD_M15, PERIOD_M30, PERIOD_H1};
bool     g_need[4] = {false, false, false, false};   // a closed candle whose upload failed: resent until it is accepted
bool is_backfilling = false;
datetime g_gap_next = 0;       // when the next gap check is due
datetime g_gap_key[];          // the start of each missing stretch the EA has tried to repair
int      g_gap_tries[];        // how often (99 = repaired, or MT5 has nothing there because the market was closed)

//+------------------------------------------------------------------+
//| Expert initialization function                                   |
//+------------------------------------------------------------------+
string g_key = "";   // API_Key with spaces, quotes and an "EA_API_KEY=" prefix removed (easy to paste along with the .env line)

string CleanKey(string k)
  {
   StringReplace(k, "EA_API_KEY=", "");
   StringReplace(k, "\"", "");
   StringReplace(k, "'", "");
   StringReplace(k, " ", "");
   StringReplace(k, "\t", "");
   StringReplace(k, "\r", "");
   StringReplace(k, "\n", "");
   return k;
  }

string LoadKeyFile()   // MQL5\Common\Files\goldsync_key.txt, written by write_ea_key.py
  {
   int h = FileOpen("goldsync_key.txt", FILE_READ | FILE_TXT | FILE_ANSI | FILE_COMMON);
   if(h == INVALID_HANDLE) return "";
   string s = FileReadString(h);
   FileClose(h);
   return s;
  }

int OnInit()
  {
   Print("GoldSync EA started. Syncing to: ", Server_URL);
   g_key = CleanKey(API_Key);
   GlobalVariablesDeleteAll("GS", TimeCurrent() - 30 * 86400);   // forget stop-management data of orders older than 30 days
   if(StringLen(g_key) == 0)   // nothing typed in the input: use the key file instead (no copy and paste needed)
     {
      g_key = CleanKey(LoadKeyFile());
      Print("GoldSync: API_Key input is empty, using goldsync_key.txt from the Common\\Files folder.");
     }
   Print("GoldSync: API key read by the EA, ", StringLen(g_key), " characters (must equal the length of EA_API_KEY in .env).");
   if(StringLen(g_key) < 32)
     {
      Alert("GoldSync: no valid key. Leave API_Key empty and run write_ea_key.py, or paste EA_API_KEY (32+ characters) from .env.");
      return(INIT_PARAMETERS_INCORRECT);
     }
   
   // Prevent multiple backfills if EA restarts quickly
   if(!is_backfilling)
     {
      is_backfilling = true;
      
      // Initial backfill of M5, M15, M30, H1 (the server ignores bars it already has)
      if(Backfill_Days > 0)
        {
         SendHistoryBulk(PERIOD_M5);
         SendHistoryBulk(PERIOD_M15);
         SendHistoryBulk(PERIOD_M30);
         SendHistoryBulk(PERIOD_H1);
        }
      
      is_backfilling = false;
      Print("All backfills complete. Switching to live mode.");
     }

   trade.SetExpertMagicNumber(Magic);
   trade.SetDeviationInPoints(Max_Slippage_Points);
   trade.SetAsyncMode(false);
   if(Allow_Live_Orders)
      Print("GoldSync: LIVE ORDERS ARE ALLOWED. Account mode: ", EnumToString((ENUM_ACCOUNT_TRADE_MODE)AccountInfoInteger(ACCOUNT_TRADE_MODE)));
   else
      Print("GoldSync: Allow_Live_Orders is false, the bot can read but will not place orders.");

   EventSetTimer(MathMax(2, Poll_Seconds));
   PollSignals();
   Heartbeat();
   return(INIT_SUCCEEDED);
  }

void OnDeinit(const int reason)
  {
   EventKillTimer();
  }

//+------------------------------------------------------------------+
//| Stop management: breakeven, then trail behind the best price.    |
//| Same rules as the simulator (distances come with the order).      |
//+------------------------------------------------------------------+
void ManagePositions()
  {
   if(!OrdersEnabled() || !AlgoOn()) return;
   double bid = SymbolInfoDouble(_Symbol, SYMBOL_BID), ask = SymbolInfoDouble(_Symbol, SYMBOL_ASK);
   double minDist = (double)SymbolInfoInteger(_Symbol, SYMBOL_TRADE_STOPS_LEVEL) * _Point + 2 * _Point;
   for(int i = PositionsTotal() - 1; i >= 0; i--)
     {
      ulong t = PositionGetTicket(i);
      if(t == 0 || PositionGetString(POSITION_SYMBOL) != _Symbol || PositionGetInteger(POSITION_MAGIC) != Magic) continue;
      string cm = PositionGetString(POSITION_COMMENT);
      if(StringFind(cm, "GS#") != 0) continue;
      string k = "GS" + StringSubstr(cm, 3);
      if(!GlobalVariableCheck(k + "_be")) continue;
      double be = GlobalVariableGet(k + "_be"), ts = GlobalVariableGet(k + "_ts"), tr = GlobalVariableGet(k + "_tr");
      if(be <= 0 && tr <= 0) continue;
      bool buy = PositionGetInteger(POSITION_TYPE) == POSITION_TYPE_BUY;
      double open = PositionGetDouble(POSITION_PRICE_OPEN), sl = PositionGetDouble(POSITION_SL), tp = PositionGetDouble(POSITION_TP);
      double best = GlobalVariableGet(k + "_best");
      if(best == 0) best = open;
      best = buy ? MathMax(best, bid) : MathMin(best, ask);
      GlobalVariableSet(k + "_best", best);
      double prof = buy ? best - open : open - best;
      double nsl = sl;
      bool is_be = false;
      if(be > 0 && prof >= be && (buy ? (sl < open) : (sl == 0 || sl > open))) { nsl = open; is_be = true; }
      if(tr > 0 && prof >= (ts > 0 ? ts : be))
        {
         double cand = buy ? best - tr : best + tr;
         if(buy ? (cand > nsl) : (nsl == 0 || cand < nsl)) { nsl = cand; is_be = false; }
        }
      nsl = NormalizeDouble(nsl, _Digits);
      if(MathAbs(nsl - sl) < 2 * _Point) continue;
      if(!is_be && MathAbs(nsl - sl) < MathMax(10 * _Point, tr * 0.1)) continue;   // do not spam the broker with tiny steps
      if(buy ? (nsl > bid - minDist) : (nsl < ask + minDist)) continue;            // too close to the market, try on a later tick
      if(trade.PositionModify(t, nsl, tp))
         Print("GoldSync ", cm, " stop moved ", sl, " -> ", nsl, is_be ? " (breakeven)" : " (trailing)");
      else
         Print("GoldSync ", cm, " stop move failed: ", trade.ResultRetcodeDescription());
     }
  }

void OnTimer()
  {
   ManagePositions();
   for(int k = 0; k < 4; k++)                                // retry closed candles that did not upload
      if(g_need[k])
        {
         if(SendBar(_Symbol, g_tfs[k], 1))
           {
            g_need[k] = false;
            SendBar(_Symbol, g_tfs[k], 2);   // best effort: the candle before it
           }
        }
   if(Send_Live_Candle) SendBar(_Symbol, PERIOD_M5, 0);   // forming candle; the closed one overwrites it later
   PollSignals();
   Heartbeat();
   GapCheck();
  }

//+------------------------------------------------------------------+
//| Expert tick function                                             |
//+------------------------------------------------------------------+
void OnTick()
  {
   ManagePositions();
   CheckLiveTouches();

   // Check if a new bar has formed on M5 to trigger a send
   datetime current_m5_time = iTime(_Symbol, PERIOD_M5, 0);
   if(current_m5_time != last_bar_time)
     {
      last_bar_time = current_m5_time;
      
      // Closed candles overwrite the forming snapshot. A failed upload is remembered and retried (OnTimer),
      // otherwise the website would keep the half-finished values of that candle.
      for(int k = 0; k < 4; k++)
         if(!SendBar(_Symbol, g_tfs[k], 1)) g_need[k] = true;
      SendBar(_Symbol, PERIOD_M5, 2);   // cheap safety net: the candle before is sent again (upsert, harmless)
     }
  }

//+------------------------------------------------------------------+
//| Signals: fetch from the web app, draw the level, mark the touch  |
//+------------------------------------------------------------------+
void PollSignals()
  {
   char post[], result[];
   string result_headers;
   string headers = "Authorization: Bearer " + g_key + "\r\n";
   int res = WebRequest("GET", Signals_URL, headers, 5000, post, result, result_headers);
   if(res != 200) return;                       // keep what we have; try again next tick

   string body = CharArrayToString(result, 0, WHOLE_ARRAY, CP_UTF8);
   string lines[];
   int n = StringSplit(body, '\n', lines);

   ArrayResize(signals, 0);
   long offset = (long)(TimeTradeServer() - TimeGMT());   // UTC -> broker clock
   for(int i = 0; i < n; i++)
     {
      string f[];
      if(StringSplit(lines[i], ';', f) < 5) continue;
      StringTrimRight(f[4]); StringTrimLeft(f[4]);
      if(f[4] != _Symbol) continue;              // only draw on the matching chart

      Signal s;
      s.id = (int)StringToInteger(f[0]);
      s.is_buy = (StringFind(f[1], "Up") >= 0);
      s.level = StringToDouble(f[2]);
      s.created = (datetime)(StringToInteger(f[3]) + offset);
      s.tracked = false;
      if(ArraySize(f) >= 6) { StringTrimRight(f[5]); StringTrimLeft(f[5]); s.tracked = (f[5] == "tracked"); }
      int k = ArraySize(signals);
      ArrayResize(signals, k + 1);
      signals[k] = s;
     }

   RemoveStaleLines();
   for(int j = 0; j < ArraySize(signals); j++)
     {
      DrawLevel(signals[j]);
      MarkHistoricalTouch(signals[j]);
     }
   ChartRedraw(0);
  }

string LineName(int id)  { return "GS_L_" + IntegerToString(id); }
string ArrowName(int id) { return "GS_A_" + IntegerToString(id); }

void DrawLevel(const Signal &s)
  {
   string name = LineName(s.id);
   string text = StringFormat("%sSignal #%d  %s limit %.2f", s.tracked ? "TRACKED (not traded)  " : "", s.id, s.is_buy ? "BUY" : "SELL", s.level);
   if(ObjectFind(0, name) < 0)
     {
      ObjectCreate(0, name, OBJ_HLINE, 0, 0, s.level);
      ObjectSetInteger(0, name, OBJPROP_STYLE, STYLE_DASH);
      ObjectSetInteger(0, name, OBJPROP_WIDTH, 1);
      ObjectSetInteger(0, name, OBJPROP_BACK, true);
     }
   ObjectSetInteger(0, name, OBJPROP_COLOR, s.tracked ? Tracked_Color : Level_Color);
   ObjectSetInteger(0, name, OBJPROP_STYLE, s.tracked ? STYLE_DOT : STYLE_DASH);   ObjectSetDouble(0, name, OBJPROP_PRICE, s.level);
   ObjectSetString(0, name, OBJPROP_TEXT, text);
   ObjectSetString(0, name, OBJPROP_TOOLTIP, text);
  }

// Drop level lines of signals that are no longer active (arrows stay as a record).
void RemoveStaleLines()
  {
   for(int i = ObjectsTotal(0, 0, -1) - 1; i >= 0; i--)
     {
      string name = ObjectName(0, i, 0, -1);
      if(StringFind(name, "GS_L_") != 0) continue;
      int id = (int)StringToInteger(StringSubstr(name, 5));
      bool active = false;
      for(int j = 0; j < ArraySize(signals); j++)
         if(signals[j].id == id) { active = true; break; }
      if(!active) ObjectDelete(0, name);
     }
  }

void PlaceArrow(const Signal &s, datetime when, double price)
  {
   string name = ArrowName(s.id);
   if(ObjectFind(0, name) >= 0) return;
   ObjectCreate(0, name, s.is_buy ? OBJ_ARROW_BUY : OBJ_ARROW_SELL, 0, when, price);
   ObjectSetInteger(0, name, OBJPROP_COLOR, s.tracked ? Tracked_Color : (s.is_buy ? Buy_Color : Sell_Color));
   ObjectSetInteger(0, name, OBJPROP_WIDTH, s.tracked ? 1 : 3);
   ObjectSetString(0, name, OBJPROP_TOOLTIP,
                   StringFormat("%sSignal #%d: price reached %.2f (%s)", s.tracked ? "TRACKED (not traded) " : "", s.id, s.level, s.is_buy ? "BUY" : "SELL"));
   Alert(StringFormat("GoldSync %ssignal #%d: price reached %.2f - %s", s.tracked ? "TRACKED (not traded) " : "", s.id, s.level, s.is_buy ? "BUY" : "SELL"));
  }

// If price already reached the level after the signal was created, mark where it happened.
void MarkHistoricalTouch(const Signal &s)
  {
   if(ObjectFind(0, ArrowName(s.id)) >= 0) return;
   MqlRates r[];
   int got = CopyRates(_Symbol, PERIOD_M1, s.created, TimeCurrent(), r);
   for(int i = 0; i < got; i++)
     {
      bool hit = s.is_buy ? (r[i].low <= s.level) : (r[i].high >= s.level);
      if(hit) { PlaceArrow(s, r[i].time, s.level); return; }
     }
  }

// Live: mark the moment price touches the level.
void CheckLiveTouches()
  {
   int n = ArraySize(signals);
   if(n == 0) return;
   double bid = SymbolInfoDouble(_Symbol, SYMBOL_BID);
   for(int i = 0; i < n; i++)
     {
      if(ObjectFind(0, ArrowName(signals[i].id)) >= 0) continue;
      bool hit = signals[i].is_buy ? (bid <= signals[i].level) : (bid >= signals[i].level);
      if(hit) { PlaceArrow(signals[i], TimeCurrent(), signals[i].level); ChartRedraw(0); }
     }
  }

//+------------------------------------------------------------------+
//| Function to send historical bars                                 |
//+------------------------------------------------------------------+
//| History backfill: completed bars, oldest first, sent in chunks   |
//+------------------------------------------------------------------+
string BarJson(ENUM_TIMEFRAMES tf, const MqlRates &r)
  {
   return StringFormat(
      "{\"symbol\":\"%s\",\"timeframe\":\"%d\",\"time\":%d,\"open\":%.5f,\"high\":%.5f,\"low\":%.5f,\"close\":%.5f,\"volume\":%d,\"spread\":%d}",
      _Symbol, tf, r.time, r.open, r.high, r.low, r.close, r.tick_volume, r.spread);
  }

bool PostBulk(const string json)
  {
   char post_data[], result[];
   string result_headers;
   StringToCharArray(json, post_data, 0, StringLen(json), CP_UTF8);
   string headers = "Content-Type: application/json\r\n";
   headers += "Authorization: Bearer " + g_key + "\r\n";
   int res = WebRequest("POST", Bulk_URL, headers, 15000, post_data, result, result_headers);
   if(res == 200) return true;
   if(res == -1) Print("Backfill: WebRequest failed (error ", GetLastError(), "). Check the URL whitelist for ", Bulk_URL);
   else Print("Backfill: server responded with code ", res);
   return false;
  }

void SendHistoryBulk(ENUM_TIMEFRAMES tf)
  {
   int minutes = PeriodSeconds(tf) / 60;
   int days = (tf == PERIOD_M5) ? MathMax(Backfill_Days_M5, Backfill_Days) : Backfill_Days;
   int want = days * 1440 / minutes;
   int chunk = MathMax(50, MathMin(Chunk_Size, 2000));

   MqlRates rates[];
   ArraySetAsSeries(rates, false);               // index 0 = oldest
   int got = CopyRates(_Symbol, tf, 1, want, rates); // shift 1 = last COMPLETED bar
   if(got <= 0)
     {
      Print("Backfill ", EnumToString(tf), ": no history available (error ", GetLastError(), ")");
      return;
     }
   Print("Backfill ", EnumToString(tf), ": sending ", got, " bars (asked for ", want, ")");

   int sent = 0;
   for(int start = 0; start < got; start += chunk)
     {
      int end = MathMin(start + chunk, got);
      string json = "{\"bars\":[";
      for(int i = start; i < end; i++)
        {
         if(i > start) json += ",";
         json += BarJson(tf, rates[i]);
        }
      json += "]}";
      if(!PostBulk(json)) return;                // stop on the first failure; retried on next start
      sent += end - start;
     }
   Print("Backfill ", EnumToString(tf), " done: ", sent, " bars. Oldest: ", TimeToString(rates[0].time));
  }

//+------------------------------------------------------------------+
//| Gap filling: send the M5 candles the server does not have        |
//+------------------------------------------------------------------+
string GapsUrl()
  {
   int p = StringFind(Bulk_URL, "/api/ingest/bulk");
   return (p >= 0 ? StringSubstr(Bulk_URL, 0, p) : Bulk_URL) + "/api/bars/gaps";
  }

int GapSlot(const datetime key)
  {
   for(int i = 0; i < ArraySize(g_gap_key); i++)
      if(g_gap_key[i] == key) return i;
   if(ArraySize(g_gap_key) >= 400) { ArrayResize(g_gap_key, 0); ArrayResize(g_gap_tries, 0); }   // bounded memory
   int n = ArraySize(g_gap_key);
   ArrayResize(g_gap_key, n + 1);
   ArrayResize(g_gap_tries, n + 1);
   g_gap_key[n] = key;
   g_gap_tries[n] = 0;
   return n;
  }

// Send the M5 candles from..to (broker time, inclusive) marked as a repair. Returns how many were sent, -1 if the server did not accept them.
int SendM5Range(const datetime from, const datetime to)
  {
   if(to < from) return 0;
   MqlRates rates[];
   ArraySetAsSeries(rates, false);               // index 0 = oldest
   int got = CopyRates(_Symbol, PERIOD_M5, from, to, rates);
   if(got <= 0) return 0;
   int chunk = MathMax(50, MathMin(Chunk_Size, 2000));
   for(int start = 0; start < got; start += chunk)
     {
      int end = MathMin(start + chunk, got);
      string json = "{\"source\":\"gapfill\",\"bars\":[";
      for(int i = start; i < end; i++)
        {
         if(i > start) json += ",";
         json += BarJson(PERIOD_M5, rates[i]);
        }
      json += "]}";
      if(!PostBulk(json)) return -1;
     }
   return got;
  }

// Repair one stretch. A stretch MT5 has no candles for (the market was closed) is given up after 3 tries, because
// right after a reconnect MT5 may still be downloading that history.
void RepairStretch(const datetime key, const datetime from, const datetime to)
  {
   int slot = GapSlot(key);
   if(g_gap_tries[slot] >= 3) return;
   int sent = SendM5Range(from, to);
   if(sent < 0) return;                          // the server did not accept it: try again at the next check
   if(sent > 0)
     {
      g_gap_tries[slot] = 99;
      Print("GoldSync gap fill: sent ", sent, " M5 candles of ", _Symbol, " between ", TimeToString(from), " and ", TimeToString(to));
     }
   else g_gap_tries[slot]++;
  }

void GapCheck()
  {
   if(Gap_Check_Minutes <= 0 || is_backfilling) return;
   datetime now = TimeCurrent();
   if(now < g_gap_next) return;
   g_gap_next = now + Gap_Check_Minutes * 60;

   char post[], result[];
   string result_headers;
   string headers = "Authorization: Bearer " + g_key + "\r\n";
   string url = GapsUrl() + "?symbol=" + _Symbol + "&days=" + IntegerToString(MathMax(1, MathMin(Gap_Look_Days, 14)));
   if(WebRequest("GET", url, headers, 5000, post, result, result_headers) != 200)
     {
      g_gap_next = now + 60;                      // the server is not reachable: ask again in a minute
      return;
     }
   string lines[];
   int n = StringSplit(CharArrayToString(result, 0, WHOLE_ARRAY, CP_UTF8), '\n', lines);
   datetime mine = iTime(_Symbol, PERIOD_M5, 1); // my newest COMPLETED candle
   if(mine <= 0) return;
   for(int i = 0; i < n; i++)
     {
      string f[];
      int k = StringSplit(lines[i], ';', f);
      if(k < 2) continue;
      datetime a = (datetime)StringToInteger(f[1]);
      if(f[0] == "L")
        {
         // the tail: the server stopped receiving candles (a long outage), so everything after its newest one is missing
         if(a > 0 && mine - a > 600)
            RepairStretch(a, MathMax(a + 300, mine - 14 * 86400), mine);
        }
      else if(f[0] == "H" && k >= 3)
        {
         datetime b = (datetime)StringToInteger(f[2]);
         RepairStretch(a, a + 300, b - 300);      // a hole in the middle: the candles after `a` and before `b`
        }
     }
  }

//+------------------------------------------------------------------+
//| Function to format and send a single bar via WebRequest          |
//+------------------------------------------------------------------+
bool SendBar(string symbol, ENUM_TIMEFRAMES tf, int shift)
  {
   MqlRates rates[];
   if(CopyRates(symbol, tf, shift, 1, rates) <= 0) return false;
   
   // Format JSON string
   string json = StringFormat(
      "{\"symbol\":\"%s\",\"timeframe\":\"%d\",\"time\":%d,\"open\":%.5f,\"high\":%.5f,\"low\":%.5f,\"close\":%.5f,\"volume\":%d,\"spread\":%d}",
      symbol, tf, rates[0].time, rates[0].open, rates[0].high, rates[0].low, rates[0].close, rates[0].tick_volume, rates[0].spread
   );
   
   char post_data[];
   StringToCharArray(json, post_data, 0, StringLen(json), CP_UTF8);
   
   char result[];
   string result_headers;
   
   string headers = "Content-Type: application/json\r\n";
   headers += "Authorization: Bearer " + g_key + "\r\n";
   
   int res = WebRequest("POST", Server_URL, headers, 5000, post_data, result, result_headers);
   
   if(res == 200) return true;
   if(res != -1)
      Print("Server responded with code: ", res, " (", EnumToString(tf), " shift ", shift, ")");
   else
      Print("Error -1: WebRequest failed. Check URL whitelist.");
   return false;
  }
//+------------------------------------------------------------------+

//+------------------------------------------------------------------+
//| Bot: report the account and the bot orders, execute commands     |
//+------------------------------------------------------------------+
string Esc(string t)
  {
   StringReplace(t, "\\", "\\\\");
   StringReplace(t, "\"", "'");
   return t;
  }

bool RealAccountBlocked()
  {
   return (ENUM_ACCOUNT_TRADE_MODE)AccountInfoInteger(ACCOUNT_TRADE_MODE) == ACCOUNT_TRADE_MODE_REAL && !Allow_Real_Account;
  }

bool OrdersEnabled() { return Allow_Live_Orders && !RealAccountBlocked() && AccountInfoInteger(ACCOUNT_TRADE_ALLOWED); }
bool AlgoOn()        { return TerminalInfoInteger(TERMINAL_TRADE_ALLOWED) && MQLInfoInteger(MQL_TRADE_ALLOWED); }

int HeldCount()
  {
   int n = 0;
   for(int i = 0; i < PositionsTotal(); i++)
     {
      ulong t = PositionGetTicket(i);
      if(t > 0 && PositionGetString(POSITION_SYMBOL) == _Symbol && PositionGetInteger(POSITION_MAGIC) == Magic) n++;
     }
   for(int i = 0; i < OrdersTotal(); i++)
     {
      ulong t = OrderGetTicket(i);
      if(t > 0 && OrderGetString(ORDER_SYMBOL) == _Symbol && OrderGetInteger(ORDER_MAGIC) == Magic) n++;
     }
   return n;
  }

void AddFailure(const long id, const string why)
  {
   if(failed_json != "") failed_json += ",";
   failed_json += StringFormat("{\"id\":%d,\"reason\":\"%s\"}", id, Esc(why));
   Print("GoldSync order #", id, " failed: ", why);
  }

string PositionsJson()
  {
   string out = "";
   for(int i = 0; i < PositionsTotal(); i++)
     {
      ulong t = PositionGetTicket(i);
      if(t == 0 || PositionGetString(POSITION_SYMBOL) != _Symbol || PositionGetInteger(POSITION_MAGIC) != Magic) continue;
      if(out != "") out += ",";
      out += StringFormat("{\"ticket\":%I64u,\"comment\":\"%s\",\"price_open\":%.5f,\"sl\":%.5f,\"profit\":%.2f}",
                          t, Esc(PositionGetString(POSITION_COMMENT)), PositionGetDouble(POSITION_PRICE_OPEN),
                          PositionGetDouble(POSITION_SL),
                          PositionGetDouble(POSITION_PROFIT) + PositionGetDouble(POSITION_SWAP));
     }
   return out;
  }

string PendingsJson()
  {
   string out = "";
   for(int i = 0; i < OrdersTotal(); i++)
     {
      ulong t = OrderGetTicket(i);
      if(t == 0 || OrderGetString(ORDER_SYMBOL) != _Symbol || OrderGetInteger(ORDER_MAGIC) != Magic) continue;
      if(out != "") out += ",";
      out += StringFormat("{\"ticket\":%I64u,\"comment\":\"%s\"}", t, Esc(OrderGetString(ORDER_COMMENT)));
     }
   return out;
  }

// Positions the bot closed in the last 3 days: opening comment (GS#id) + prices + net profit.
string ClosedJson()
  {
   string out = "";
   if(!HistorySelect(TimeCurrent() - 3 * 86400, TimeCurrent() + 60)) return out;
   int total = HistoryDealsTotal(), sent = 0;
   for(int i = total - 1; i >= 0 && sent < 20; i--)
     {
      ulong d = HistoryDealGetTicket(i);
      if(d == 0) continue;
      long entry = HistoryDealGetInteger(d, DEAL_ENTRY);
      if(entry != DEAL_ENTRY_OUT && entry != DEAL_ENTRY_OUT_BY) continue;
      if(HistoryDealGetInteger(d, DEAL_MAGIC) != Magic || HistoryDealGetString(d, DEAL_SYMBOL) != _Symbol) continue;
      long pos = HistoryDealGetInteger(d, DEAL_POSITION_ID);
      string comment = "";
      double open_price = 0, net = 0;
      for(int k = 0; k < total; k++)
        {
         ulong e = HistoryDealGetTicket(k);
         if(e == 0 || HistoryDealGetInteger(e, DEAL_POSITION_ID) != pos) continue;
         net += HistoryDealGetDouble(e, DEAL_PROFIT) + HistoryDealGetDouble(e, DEAL_COMMISSION)
              + HistoryDealGetDouble(e, DEAL_SWAP) + HistoryDealGetDouble(e, DEAL_FEE);
         if(HistoryDealGetInteger(e, DEAL_ENTRY) == DEAL_ENTRY_IN)
           {
            comment = HistoryDealGetString(e, DEAL_COMMENT);
            open_price = HistoryDealGetDouble(e, DEAL_PRICE);
           }
        }
      if(StringFind(comment, "GS#") != 0) continue;
      if(out != "") out += ",";
      out += StringFormat("{\"ticket\":%d,\"comment\":\"%s\",\"price_open\":%.5f,\"price_close\":%.5f,\"profit\":%.2f}",
                          pos, Esc(comment), open_price, HistoryDealGetDouble(d, DEAL_PRICE), net);
      sent++;
     }
   return out;
  }

bool CheckStops(const bool is_buy, const double ref, const double sl, const double tp, string &why)
  {
   if(is_buy && (sl >= ref || (tp > 0 && tp <= ref))) { why = "stop/target on the wrong side of the price"; return false; }   // tp = 0: runner, no target
   if(!is_buy && (sl <= ref || (tp > 0 && tp >= ref))) { why = "stop/target on the wrong side of the price"; return false; }
   return true;
  }

void PlaceOrder(const long id, const bool is_buy, double vol, double entry, double sl, double tp, const bool market,
                const double be_dist, const double trail_start_dist, const double trail_dist)
  {
   string why = "";
   if(!OrdersEnabled() || !AlgoOn())
     { AddFailure(id, "orders are disabled in the EA (Allow_Live_Orders / AutoTrading / real-account lock)"); return; }
   if(HeldCount() >= Max_Open_Orders)
     { AddFailure(id, "EA limit of " + IntegerToString(Max_Open_Orders) + " open orders reached"); return; }

   double step = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_STEP);
   double vmin = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_MIN);
   double vmax = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_MAX);
   if(step > 0) vol = MathFloor(vol / step + 1e-9) * step;
   vol = MathMin(MathMax(vol, vmin), vmax);
   entry = NormalizeDouble(entry, _Digits);
   sl = NormalizeDouble(sl, _Digits);
   tp = NormalizeDouble(tp, _Digits);
   double ask = SymbolInfoDouble(_Symbol, SYMBOL_ASK), bid = SymbolInfoDouble(_Symbol, SYMBOL_BID);
   string comment = "GS#" + IntegerToString(id);
   bool ok = false;

   if(market)   // market mode: enter now at the current price, unless it already ran away from the signal
     {
      double cur = is_buy ? ask : bid;
      // The signal price is a candle close, which is a BID. Compare the bid with it for both sides so the spread on a buy is
      // not mistaken for price movement; the spread is limited separately. Everything is measured in R, the stop distance,
      // because a fixed number of points means a different thing on gold and on Bitcoin.
      double risk = MathAbs(entry - sl);
      if(risk <= 0) { AddFailure(id, "the signal has no stop distance, market entry skipped"); return; }
      double worse = is_buy ? (bid - entry) : (entry - bid);   // > 0: price already moved the trade's way, so the fill is worse
      if(worse > Max_Entry_Drift_R * risk)
        { AddFailure(id, "price already moved " + DoubleToString(worse / risk, 2) + "R past the signal price (limit " + DoubleToString(Max_Entry_Drift_R, 2) + "R), market entry skipped"); return; }
      if(-worse > Max_Entry_Against_R * risk)
        { AddFailure(id, "price already moved " + DoubleToString(-worse / risk, 2) + "R against the signal (limit " + DoubleToString(Max_Entry_Against_R, 2) + "R), market entry skipped"); return; }
      if((ask - bid) > Max_Spread_R * risk)
        { AddFailure(id, "spread " + DoubleToString(ask - bid, _Digits) + " is " + DoubleToString((ask - bid) / risk, 2) + "R (limit " + DoubleToString(Max_Spread_R, 2) + "R), market entry skipped"); return; }
      if(!CheckStops(is_buy, cur, sl, tp, why)) { AddFailure(id, why); return; }
      ok = is_buy ? trade.Buy(vol, _Symbol, 0, sl, tp, comment) : trade.Sell(vol, _Symbol, 0, sl, tp, comment);
     }
   else if(is_buy)
     {
      if(ask <= entry)   // price is already at or below the level: take it now
        {
         if(!CheckStops(true, ask, sl, tp, why)) { AddFailure(id, why); return; }
         ok = trade.Buy(vol, _Symbol, 0, sl, tp, comment);
        }
      else
        {
         if(!CheckStops(true, entry, sl, tp, why)) { AddFailure(id, why); return; }
         ok = trade.BuyLimit(vol, entry, _Symbol, sl, tp, ORDER_TIME_GTC, 0, comment);
        }
     }
   else
     {
      if(bid >= entry)
        {
         if(!CheckStops(false, bid, sl, tp, why)) { AddFailure(id, why); return; }
         ok = trade.Sell(vol, _Symbol, 0, sl, tp, comment);
        }
      else
        {
         if(!CheckStops(false, entry, sl, tp, why)) { AddFailure(id, why); return; }
         ok = trade.SellLimit(vol, entry, _Symbol, sl, tp, ORDER_TIME_GTC, 0, comment);
        }
     }
   if(!ok) AddFailure(id, trade.ResultRetcodeDescription() + " (" + IntegerToString((int)trade.ResultRetcode()) + ")");
   else
     {
      // stop management for this order (survives an EA or terminal restart: global variables are saved by MT5)
      string k = "GS" + IntegerToString(id);
      GlobalVariableSet(k + "_be", be_dist);
      GlobalVariableSet(k + "_ts", trail_start_dist);
      GlobalVariableSet(k + "_tr", trail_dist);
      GlobalVariableSet(k + "_best", 0);
      Print("GoldSync placed ", comment, " ", is_buy ? "BUY" : "SELL", " ", vol, " ", _Symbol, " entry ", entry, " SL ", sl, " TP ", tp,
            " manage: BE ", be_dist, " trail from ", trail_start_dist, " by ", trail_dist);
     }
  }

void CancelOrder(const ulong ticket)
  {
   if(!OrderSelect(ticket)) return;                       // already gone
   if(OrderGetInteger(ORDER_MAGIC) != Magic) return;      // never touch someone else's order
   if(!trade.OrderDelete(ticket)) Print("GoldSync: cancel of ", ticket, " failed: ", trade.ResultRetcodeDescription());
  }

void Heartbeat()
  {
   string acc = StringFormat(
      "{\"login\":%d,\"server\":\"%s\",\"name\":\"%s\",\"company\":\"%s\",\"currency\":\"%s\",\"balance\":%.2f,\"equity\":%.2f,\"leverage\":%d,\"mode\":\"%s\"}",
      AccountInfoInteger(ACCOUNT_LOGIN), Esc(AccountInfoString(ACCOUNT_SERVER)), Esc(AccountInfoString(ACCOUNT_NAME)),
      Esc(AccountInfoString(ACCOUNT_COMPANY)), AccountInfoString(ACCOUNT_CURRENCY),
      AccountInfoDouble(ACCOUNT_BALANCE), AccountInfoDouble(ACCOUNT_EQUITY), AccountInfoInteger(ACCOUNT_LEVERAGE),
      (ENUM_ACCOUNT_TRADE_MODE)AccountInfoInteger(ACCOUNT_TRADE_MODE) == ACCOUNT_TRADE_MODE_REAL ? "real" :
      ((ENUM_ACCOUNT_TRADE_MODE)AccountInfoInteger(ACCOUNT_TRADE_MODE) == ACCOUNT_TRADE_MODE_DEMO ? "demo" : "contest"));

   string json = "{\"symbol\":\"" + _Symbol + "\",\"version\":\"1.17\",\"account\":" + acc
               + ",\"orders_enabled\":" + (OrdersEnabled() ? "true" : "false")
               + ",\"algo\":" + (AlgoOn() ? "true" : "false")
               + ",\"positions\":[" + PositionsJson() + "],\"pendings\":[" + PendingsJson()
               + "],\"closed\":[" + ClosedJson() + "],\"failed\":[" + failed_json + "]}";

   char post[], result[];
   string result_headers;
   StringToCharArray(json, post, 0, StringLen(json), CP_UTF8);
   string headers = "Content-Type: application/json\r\nAuthorization: Bearer " + g_key + "\r\n";
   int res = WebRequest("POST", Heartbeat_URL, headers, 8000, post, result, result_headers);
   if(res != 200) return;                                  // failures stay queued and are reported next time
   failed_json = "";

   string body = CharArrayToString(result, 0, WHOLE_ARRAY, CP_UTF8);
   string lines[];
   int n = StringSplit(body, '\n', lines);
   for(int i = 0; i < n; i++)
     {
      string f[];
      StringTrimRight(lines[i]); StringTrimLeft(lines[i]);
      int k = StringSplit(lines[i], ';', f);
      if(k >= 8 && f[0] == "PLACE")
        {
         if(f[2] != _Symbol) continue;
         PlaceOrder(StringToInteger(f[1]), f[3] == "buy", StringToDouble(f[4]), StringToDouble(f[5]), StringToDouble(f[6]), StringToDouble(f[7]), k >= 9 && f[8] == "1",
                    k >= 12 ? StringToDouble(f[9]) : 0, k >= 12 ? StringToDouble(f[10]) : 0, k >= 12 ? StringToDouble(f[11]) : 0);
        }
      else if(k >= 3 && f[0] == "CANCEL")
         CancelOrder((ulong)StringToInteger(f[2]));
     }
  }
