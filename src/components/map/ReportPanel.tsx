import React, { useEffect, useRef, useState } from 'react';
import { ArrowLeft, Check, Loader2, LogIn, MailX, MapPin, Mic, Send, Square, UserRound } from 'lucide-react';
import { Link } from 'react-router';
import { Button } from '@/components/ui/button';
import { toast } from '@/hooks/use-toast';
import { apiUrl, jsonHeaders, readToken } from '@/lib/api';
import { clearReportDraft, readReportDraft, saveReportDraft } from '@/lib/reportDraft';
import { clearSession } from '@/lib/session';
import { MAX_REPORT_CHARS, cleanReportText, contactStatus, countsTowardRoutes, emailAlertsOn, reportToast } from '@/lib/reportAlert';
import { devicePosition, reportLocation } from '@/lib/reportLocation';
import { cn } from '@/lib/utils';
import type { LatLon } from '@/lib/mapSetup';
import type { StoredUser } from '@/lib/storedUser';

// The browser speech API is not in the TypeScript DOM library yet, so these
// cover only the parts this panel touches.
interface SpeechRecognitionResultEvent {
  results: ArrayLike<ArrayLike<{ transcript: string }>>;
}

interface SpeechRecognitionLike {
  lang: string;
  interimResults: boolean;
  maxAlternatives: number;
  onresult: ((event: SpeechRecognitionResultEvent) => void) | null;
  onerror: ((event: Event) => void) | null;
  onend: (() => void) | null;
  start: () => void;
  stop: () => void;
}

type SpeechRecognitionConstructor = new () => SpeechRecognitionLike;

type Phase = 'idle' | 'recording' | 'sending' | 'sent';

function speechRecognition(): SpeechRecognitionConstructor | undefined {
  const w = window as Window & {
    SpeechRecognition?: SpeechRecognitionConstructor;
    webkitSpeechRecognition?: SpeechRecognitionConstructor;
  };
  return w.SpeechRecognition || w.webkitSpeechRecognition;
}

export const ReportHeader = ({ onBack }: { onBack: () => void }) => (
  <div className="flex items-center gap-2">
    <Button variant="ghost" size="icon" onClick={onBack} aria-label="Back" className="-ml-2.5">
      <ArrowLeft className="h-5 w-5" />
    </Button>
    <div>
      <p className="text-[19px] font-semibold tracking-tight">Report an incident</p>
      <p className="text-[13px] text-muted-foreground">Say or type what happened</p>
    </div>
  </div>
);

interface ReportBodyProps {
  user: StoredUser | null;
  /** The map pin, sent and labelled as only that when the device will not share its position. */
  fallbackLocation: LatLon;
  /** True once the map screen learns the server no longer accepts the token. */
  signedOut?: boolean;
  /** Called when the server turns the token away while sending a report. */
  onSignedOut?: () => void;
  /** Called once the server has saved a report. */
  onSent?: () => void;
}

export const ReportBody = ({ user, fallbackLocation, signedOut = false, onSignedOut, onSent }: ReportBodyProps) => {
  const [phase, setPhase] = useState<Phase>('idle');
  const [transcript, setTranscript] = useState('');
  const [typed, setTyped] = useState(() => readReportDraft());
  const [gps, setGps] = useState<LatLon | null>(null);
  const [gpsDenied, setGpsDenied] = useState(false);
  const positionRef = useRef<Promise<LatLon | null>>(Promise.resolve(null));
  const recognitionRef = useRef<SpeechRecognitionLike | null>(null);
  const [hadToken] = useState(() => !!readToken());
  // Set when the server turned the token away while sending a report.
  const [expired, setExpired] = useState(false);
  const signedIn = hadToken && !expired && !signedOut;
  // Whether the server can email emergency contacts at all (null until known).
  const [alertsOn, setAlertsOn] = useState<boolean | null>(null);

  useEffect(() => {
    let active = true;
    fetch(apiUrl('/alerts'))
      .then((res) => (res.ok ? res.json() : null))
      .then((data) => { if (active) setAlertsOn(emailAlertsOn(data)); })
      .catch(() => {});
    return () => { active = false; };
  }, []);

  useEffect(() => {
    let active = true;
    const position = devicePosition(navigator.geolocation);
    positionRef.current = position;
    position.then((coords) => {
      if (!active) return;
      if (coords) setGps(coords);
      else setGpsDenied(true);
    });
    return () => {
      active = false;
      recognitionRef.current?.stop();
    };
  }, []);

  const contact = user?.emergency_contact?.email;

  const submit = async (text: string): Promise<boolean> => {
    const token = readToken();
    if (!token) return false;
    setPhase('sending');
    try {
      const place = await reportLocation(positionRef.current, fallbackLocation);
      const res = await fetch(apiUrl('/report_audio'), {
        method: 'POST',
        headers: jsonHeaders(token),
        body: JSON.stringify({ transcript: text, lat: place.coords[0], lon: place.coords[1], location_source: place.source }),
      });
      const data = await res.json().catch(() => ({}));
      if (res.status === 401) {
        // The sign in ran out. Keep what they wrote so it is still here
        // after they sign in again, instead of losing it.
        clearSession();
        saveReportDraft(text);
        setTyped(text);
        setExpired(true);
        onSignedOut?.();
        setPhase('idle');
        toast({
          variant: 'destructive',
          title: 'Sign in again to send this',
          description: 'Your sign in ran out. What you wrote is kept. If you are in danger, call 911.',
        });
        return false;
      }
      if (!res.ok) throw new Error(data.error || 'The report could not be sent.');
      setPhase('sent');
      clearReportDraft();
      onSent?.();
      const status = contactStatus(data);
      if (status === 'alerts_off') setAlertsOn(false);
      const message = reportToast(status, countsTowardRoutes(data));
      toast({
        variant: message.warn ? 'destructive' : 'default',
        title: message.title,
        description: message.description,
      });
      return true;
    } catch (err) {
      setPhase('idle');
      toast({
        variant: 'destructive',
        title: 'Report not sent',
        description: err instanceof Error && err.message !== 'Failed to fetch' ? err.message : 'Check your connection and try again.',
      });
      return false;
    }
  };

  const sendTyped = async (event: React.FormEvent) => {
    event.preventDefault();
    const text = cleanReportText(typed);
    if (!text || phase === 'sending' || phase === 'recording') return;
    setTranscript(text);
    if (await submit(text)) setTyped('');
  };

  const start = () => {
    const Recognition = speechRecognition();
    if (!Recognition) {
      toast({ variant: 'destructive', title: 'Voice input unavailable', description: 'Type what happened in the box below instead.' });
      return;
    }
    const recognition = new Recognition();
    recognition.lang = 'en-US';
    recognition.interimResults = false;
    recognition.maxAlternatives = 1;
    recognition.onresult = (event) => {
      const text = event.results[0][0].transcript;
      setTranscript(text);
      submit(text);
    };
    recognition.onerror = () => {
      setPhase('idle');
      toast({ variant: 'destructive', title: 'Could not hear that', description: 'Please try again.' });
    };
    recognition.onend = () => setPhase((p) => (p === 'recording' ? 'idle' : p));
    recognitionRef.current = recognition;
    setTranscript('');
    setPhase('recording');
    recognition.start();
  };

  const stop = () => recognitionRef.current?.stop();

  if (!signedIn) {
    return (
      <div className="space-y-4 py-2 text-center">
        <p className="text-[14px] text-muted-foreground">
          {typed
            ? 'Your sign in ran out. Sign in again and your report will be here to send.'
            : 'Sign in so a report can alert your emergency contact.'}
        </p>
        <Button asChild size="lg" className="w-full">
          <Link to="/login"><LogIn /> Sign in</Link>
        </Button>
      </div>
    );
  }

  const recording = phase === 'recording';

  return (
    <div className="space-y-6">
      <div className="flex flex-col items-center gap-4 pt-2">
        <div className="relative grid h-36 w-36 place-items-center">
          {recording && (
            <>
              <span className="absolute inset-0 rounded-full bg-foreground/20 animate-ripple" />
              <span className="absolute inset-0 rounded-full bg-foreground/20 animate-ripple [animation-delay:0.6s]" />
            </>
          )}
          <button
            type="button"
            onClick={recording ? stop : start}
            disabled={phase === 'sending'}
            aria-label={recording ? 'Stop recording' : 'Start recording'}
            className={cn(
              'press relative grid h-28 w-28 place-items-center rounded-full bg-foreground text-background shadow-xl transition-[transform,box-shadow] duration-300 disabled:opacity-60',
              recording && 'scale-105',
            )}
          >
            {phase === 'sending' ? <Loader2 className="h-9 w-9 animate-spin" />
              : phase === 'sent' ? <Check className="h-10 w-10" />
              : recording ? <Square className="h-8 w-8 fill-current" />
              : <Mic className="h-10 w-10" />}
          </button>
        </div>
        <p className={cn('text-[14px] font-medium', recording && 'shimmer-text')}>
          {phase === 'recording' ? 'Listening' : phase === 'sending' ? 'Sending your report' : phase === 'sent' ? 'Report sent' : 'Tap to start speaking'}
        </p>
        {transcript && (
          <p className="max-w-sm rounded-2xl bg-muted px-4 py-3 text-center text-[14px] italic animate-fade-up">“{transcript}”</p>
        )}
      </div>

      <form onSubmit={sendTyped} className="flex items-end gap-2">
        <label htmlFor="typed-report" className="sr-only">Type what happened</label>
        <textarea
          id="typed-report"
          value={typed}
          onChange={(e) => setTyped(e.target.value)}
          maxLength={MAX_REPORT_CHARS}
          rows={2}
          placeholder="Or type what happened"
          disabled={phase === 'sending'}
          className="min-h-[52px] flex-1 resize-none rounded-2xl border border-border/70 bg-background px-4 py-3 text-[16px] leading-snug placeholder:text-muted-foreground focus:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-60 md:text-[14px]"
        />
        <Button type="submit" size="icon" aria-label="Send typed report"
          disabled={!cleanReportText(typed) || phase === 'sending' || recording}
          className="h-[52px] w-[52px] shrink-0 rounded-2xl">
          <Send />
        </Button>
      </form>

      <ul className="divide-y divide-border/70 rounded-2xl border border-border/70">
        <InfoRow icon={<MapPin />} title={gps ? 'Using your current location' : gpsDenied ? 'Your location is not shared' : 'Finding your location'}
          text={gps ? `${gps[0].toFixed(4)}, ${gps[1].toFixed(4)}`
            : gpsDenied ? 'Say where you are in the report. Without a location it is saved but not put on the map.'
              : 'Your report will wait a few seconds for it.'} wrap={!gps} />
        <InfoRow icon={<UserRound />} title={contact ? 'Emergency contact' : 'No emergency contact yet'}
          text={contact ?? 'Add one in your profile so reports can alert them.'}
          action={!contact ? <Link to="/profile" className="text-[13px] font-medium underline underline-offset-4">Add</Link> : undefined} />
        {contact && alertsOn === false && (
          <InfoRow icon={<MailX />} title="Email alerts are off"
            text="Reports are saved, but your contact will not be emailed. Call them if you need help." wrap />
        )}
      </ul>
    </div>
  );
};

const InfoRow = ({ icon, title, text, action, wrap }: { icon: React.ReactNode; title: string; text: string; action?: React.ReactNode; wrap?: boolean }) => (
  <li className="flex items-center gap-4 px-4 py-3">
    <span className="grid h-9 w-9 shrink-0 place-items-center rounded-full bg-muted [&_svg]:h-[18px] [&_svg]:w-[18px]">{icon}</span>
    <span className="min-w-0 flex-1">
      <span className="block text-[14px] font-medium">{title}</span>
      <span className={cn('block text-[13px] text-muted-foreground', !wrap && 'truncate')}>{text}</span>
    </span>
    {action}
  </li>
);
