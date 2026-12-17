import { useState, useEffect, useRef, useCallback } from 'react';
import { documentUrl, requestDocument } from '../utils/independentDocument';
export function useIndependentDocument(taskId, language, context, refreshKey) {
  const scope = JSON.stringify([taskId, language, context]);
  const active = useRef(scope); active.current = scope;
  const sequence = useRef(0);
  useEffect(() => { active.current = scope; return () => { sequence.current++; active.current = null; }; }, [scope]);
  const [snapshot, setSnapshot] = useState(null);
  const [attempt, setAttempt] = useState(0);
  const reload = useCallback(() => setAttempt(n => n + 1), []);
  useEffect(() => {
    const ticket = ++sequence.current;
    if (!taskId || !language) return;
    let alive = true;
    requestDocument(documentUrl(taskId,language,context)).then(data => {
      if(alive && ticket === sequence.current) setSnapshot({scope, data, status:'ready'});
    }).catch(() => { if(alive && ticket === sequence.current) setSnapshot({scope, status:'error'}); });
    return () => { alive = false; };
  }, [taskId, language, context, scope, refreshKey, attempt]);
  const mutate = useCallback(async (method, body, suffix = '') => {
    const ticket = ++sequence.current;
    try {
      const data = await requestDocument(documentUrl(taskId,language,context) + suffix, method, body);
      if(active.current === scope && ticket === sequence.current) setSnapshot({scope,data,status:'ready'});
      return data;
    } catch(error) {
      if(active.current === scope && error.status === 409 && error.code !== 'busy') reload();
      throw error;
    }
  }, [taskId, language, context, scope, reload]);
  const available = Boolean(taskId && language);
  return {data:available && snapshot?.scope === scope ? snapshot.data : null, status:!available ? 'missing' : snapshot?.scope === scope ? snapshot.status : 'loading', mutate, reload};
}
