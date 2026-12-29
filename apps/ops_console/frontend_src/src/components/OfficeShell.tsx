import React from "react";
import * as icons from "../flash/icons";
import { makeWorkbench, type Activity } from "../flash/workbench";
import type { OpenExcel } from "../flash/desktop-excel";
import type { ConsoleScope } from "../types";
import { api } from "../lib/api";
import type {AppKind, Lang, NavSection, OrderBatch, OrderSummary, PendingInterrupt} from "../types";
import type {ReadState} from "../lib/inbox";
import {orderText} from "../lib/orderText";
export type Jump={batchId:string;sourceRow?:number;newBatch?:boolean};
export type Shortcut={id:string;kind:AppKind;name:string};
export type ShellProps={
 scope:ConsoleScope; plansEnabled:boolean; activity:Activity; excelEnabled:boolean; openExcel?:OpenExcel;
 lang:Lang; nav:NavSection; children:React.ReactNode; go:(page:NavSection)=>void;
 setLang:(l:Lang)=>void; add:(k:AppKind)=>void; help:()=>void; auth:()=>void; dev:boolean;
 local:boolean; connected:boolean; authorized:boolean; apps:Shortcut[]; open:(k:AppKind,id:string)=>void;
 approve:(id:string)=>void; orders:(selection?:Jump)=>void; batch:OrderBatch|null; recent:OrderSummary[]; queueCount:number;
 approvals:PendingInterrupt[]; approvalState:ReadState; batchState:ReadState; version:string;
};

export const { Shell: OfficeShell, Home: TaskHome } = makeWorkbench(React, icons, api, orderText);
