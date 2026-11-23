import { createContext, useCallback, useContext, useEffect, useState } from 'react';
import { SHIFTS } from '../data/operations';
import { useAuth } from './AuthContext';
import { api } from '../api';

const OperationsPreviewContext = createContext(null);

export function OperationsPreviewProvider({ children }) {
  const { user } = useAuth();
  const storageKey = `fops_operations_preview:${user?.id || 'guest'}`;
  const [shifts, setShifts] = useState(SHIFTS);
  const [staffProfiles, setStaffProfiles] = useState({});
  const [employeeUpdates, setEmployeeUpdates] = useState({});
  const [previewEmployees, setPreviewEmployees] = useState([]);
  const [hiddenEmployeeIds, setHiddenEmployeeIds] = useState([]);
  const [attendanceOverrides, setAttendanceOverrides] = useState({});
  const [dismissedAlerts, setDismissedAlerts] = useState([]);
  const [readAlertIds, setReadAlertIds] = useState([]);
  const [attendanceRecords, setAttendanceRecords] = useState([]);
  const [loadedKey, setLoadedKey] = useState('');

  const loadAttendance = useCallback(async (startDate, endDate = startDate) => {
    const records = await api(`/attendance?startDate=${encodeURIComponent(startDate)}&endDate=${encodeURIComponent(endDate)}`);
    setAttendanceRecords((current) => [
      ...current.filter((record) => record.date < startDate || record.date > endDate),
      ...records
    ]);
    return records;
  }, []);

  useEffect(() => {
    let saved = {};
    try { saved = JSON.parse(localStorage.getItem(storageKey) || '{}'); } catch { saved = {}; }
    setShifts(saved.shifts || SHIFTS);
    setStaffProfiles(saved.staffProfiles || {});
    setEmployeeUpdates(saved.employeeUpdates || {});
    setPreviewEmployees(saved.previewEmployees || []);
    setHiddenEmployeeIds(saved.hiddenEmployeeIds || []);
    setAttendanceOverrides(saved.attendanceOverrides || {});
    setDismissedAlerts(saved.dismissedAlerts || []);
    setReadAlertIds(saved.readAlertIds || []);
    setAttendanceRecords([]);
    setLoadedKey(storageKey);
    if (!user?.id) return () => {};
    let active=true;
    const today=new Date(); const todayKey=`${today.getFullYear()}-${String(today.getMonth()+1).padStart(2,'0')}-${String(today.getDate()).padStart(2,'0')}`;
    Promise.all([api('/alert-state'),api(`/attendance?startDate=${todayKey}&endDate=${todayKey}`)]).then(async ([state,records]) => {
      if (!active) return;
      const readIds=[...new Set([...(state.readIds||[]),...(saved.readAlertIds||[])])];
      const dismissedIds=[...new Set([...(state.dismissedIds||[]),...(saved.dismissedAlerts||[])])];
      setReadAlertIds(readIds); setDismissedAlerts(dismissedIds); setAttendanceRecords(records);
      if (readIds.length!==(state.readIds||[]).length || dismissedIds.length!==(state.dismissedIds||[]).length) {
        await api('/alert-state',{method:'POST',body:JSON.stringify({readIds,dismissedIds})});
      }
    }).catch((error) => { if (active) console.warn('Could not load saved attendance and alert state:',error.message); });
    return () => { active=false; };
  }, [storageKey]);

  useEffect(() => {
    if (loadedKey !== storageKey) return;
    try {
      localStorage.setItem(storageKey, JSON.stringify({
        shifts, staffProfiles, employeeUpdates, previewEmployees, hiddenEmployeeIds,
        attendanceOverrides
      }));
    } catch (error) {
      console.warn('Could not save browser preview data:', error);
    }
  }, [storageKey, loadedKey, shifts, staffProfiles, employeeUpdates, previewEmployees, hiddenEmployeeIds, attendanceOverrides]);

  const dismissAlert = (id) => {
    const nextDismissed=[...new Set([...dismissedAlerts,id])]; const nextRead=[...new Set([...readAlertIds,id])];
    setDismissedAlerts(nextDismissed); setReadAlertIds(nextRead);
    api('/alert-state',{method:'POST',body:JSON.stringify({readIds:nextRead,dismissedIds:nextDismissed})}).catch((error)=>console.warn('Could not sync dismissed alert:',error.message));
  };
  const markAlertRead = (id) => {
    const nextRead=[...new Set([...readAlertIds,id])]; setReadAlertIds(nextRead);
    api('/alert-state',{method:'POST',body:JSON.stringify({readIds:nextRead,dismissedIds})}).catch((error)=>console.warn('Could not sync alert read state:',error.message));
  };
  const markAlertsRead = (ids) => {
    const nextRead=[...new Set([...readAlertIds,...ids])]; setReadAlertIds(nextRead);
    api('/alert-state',{method:'POST',body:JSON.stringify({readIds:nextRead,dismissedIds})}).catch((error)=>console.warn('Could not sync alert read state:',error.message));
  };

  return (
    <OperationsPreviewContext.Provider value={{
      shifts, setShifts, staffProfiles, setStaffProfiles, employeeUpdates, setEmployeeUpdates,
      previewEmployees, setPreviewEmployees, hiddenEmployeeIds, setHiddenEmployeeIds,
      attendanceOverrides, setAttendanceOverrides,
      attendanceRecords, loadAttendance, dismissedAlerts, readAlertIds, dismissAlert, markAlertRead, markAlertsRead
    }}>
      {children}
    </OperationsPreviewContext.Provider>
  );
}

export function useOperationsPreview() {
  return useContext(OperationsPreviewContext);
}
