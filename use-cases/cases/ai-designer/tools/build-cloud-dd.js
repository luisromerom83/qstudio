#!/usr/bin/env node
/**
 * Writes the sample JSON of each Quadient Cloud (Evolve) demo data definition to ../cloud-data/.
 *
 * The structure starts from cloud-data/DataBase.json, the tenant's reference data: a `Clients` array whose items
 * carry `ClientID`. Its content is kept as it is, first; each vertical appends, after it:
 *   - groups every vertical shares (Customer, Address, Document, Sender),
 *   - the vertical's own groups and arrays (Account, Policy, Billing…),
 *   - the same free slots everywhere (Free.Text1…20, Number1…10, Amount1…10, Date1…5, Flag1…5 and the tables
 *     Items1/Items2), which the wizard maps to the fields the user asks for that the vertical lacks.
 * Values carry their real type (numbers, booleans, ISO dates) so display rules can compare them.
 *
 *   node tools/build-cloud-dd.js
 */
const fs = require('fs');
const path = require('path');

const DIR = path.join(__dirname, '..', 'cloud-data');
const base = JSON.parse(fs.readFileSync(path.join(DIR, 'DataBase.json'), 'utf8').replace(/^﻿/, ''));
const baseClient = base.Clients[0];

const range = (prefix, n, value) => Object.fromEntries(Array.from({ length: n }, (_, i) => [`${prefix}${i + 1}`, value(i + 1)]));

const itemRow = i => ({
  ...range('Text', 4, c => `Fila ${i} texto ${c}`),
  ...range('Number', 2, c => i * c),
  ...range('Amount', 2, c => i * c * 100.25),
  Date1: `2026-11-${String(i).padStart(2, '0')}`
});

const freeSlots = () => ({
  Free: {
    ...range('Text', 20, i => `Texto libre ${i}`),
    ...range('Number', 10, i => i * 10),
    ...range('Amount', 10, i => i * 1250.5),
    ...range('Date', 5, i => `2026-12-${String(i * 5).padStart(2, '0')}`),
    ...range('Flag', 5, i => i % 2 === 1)
  },
  Items1: [1, 2, 3].map(itemRow),
  Items2: [1, 2].map(itemRow)
});

const common = prefix => ({
  Customer: {
    Salutation: 'Sr.', FirstName: 'José', MiddleName: 'Luis', LastName: 'Romero', FullName: 'José Luis Romero',
    Gender: 'M', CompanyName: '', TaxID: 'ROMJ800101AB1', Email: 'cliente@example.com',
    Phone: '+52 55 5555 0100', Mobile: '+52 55 5555 0199', Language: 'es_mx', PreferredChannel: 'Email'
  },
  Address: {
    Line1: 'Av. Paseo de la Reforma 222', Line2: 'Piso 10', City: 'Ciudad de México', State: 'CDMX',
    ZipCode: '06600', Country: 'México'
  },
  Document: {
    Number: `${prefix}-2026-000123`, Date: '2026-11-17', DueDate: '2026-12-17',
    Subject: 'Información importante sobre su cuenta', Channel: 'Print'
  },
  Sender: {
    Name: 'Ana Martínez', Title: 'Gerente de Atención a Clientes', Email: 'atencion@example.com',
    Phone: '800 123 4567', Branch: 'Sucursal Reforma'
  }
});

const verticals = {
  General: { prefix: 'DOC', fields: {} },

  Banking: {
    prefix: 'BAN',
    fields: {
      Account: {
        Number: '0123456789', Type: 'Cuenta de cheques', Product: 'Cuenta Plus', Currency: 'MXN',
        Balance: 45230.75, AvailableBalance: 43000.0, InterestRate: 0.035, OpenDate: '2019-03-15'
      },
      Loan: {
        Number: 'PR-778899', Product: 'Crédito personal', Amount: 150000.0, TermMonths: 36, InterestRate: 0.189,
        MonthlyPayment: 5480.3, OutstandingBalance: 98000.0, NextPaymentDate: '2026-12-05'
      },
      Card: {
        LastDigits: '4321', Type: 'Visa Oro', StatementBalance: 12850.4, MinimumPayment: 642.5,
        CutoffDate: '2026-11-10', PaymentDueDate: '2026-11-30', RewardPoints: 15420
      },
      Transactions: [
        { Date: '2026-11-02', Description: 'Depósito de nómina', Reference: 'NOM1102', Debit: 0, Credit: 25000.0, Balance: 48230.75 },
        { Date: '2026-11-05', Description: 'Pago tarjeta de crédito', Reference: 'TDC1105', Debit: 3000.0, Credit: 0, Balance: 45230.75 }
      ]
    }
  },

  Insurance: {
    prefix: 'SEG',
    fields: {
      Policy: {
        Number: 'POL-2026-55123', Product: 'Auto Total', LineOfBusiness: 'Auto', Status: 'Vigente',
        StartDate: '2026-01-01', EndDate: '2026-12-31', Premium: 14500.0, PaymentFrequency: 'Mensual',
        SumInsured: 420000.0, Deductible: 0.05
      },
      InsuredObject: { Description: 'Mazda CX-5 2024', Identifier: 'JM3KFBCM1R0123456', Year: 2024, Value: 420000.0 },
      Claim: {
        Number: 'SIN-889900', Type: 'Colisión', Status: 'En revisión', ReportDate: '2026-11-03', IncidentDate: '2026-11-01',
        Description: 'Daño en defensa trasera', ClaimedAmount: 18500.0, ApprovedAmount: 16200.0, Adjuster: 'Carlos Ruiz'
      },
      Coverages: [
        { Name: 'Daños materiales', Limit: 420000.0, Deductible: 0.05, Premium: 6200.0 },
        { Name: 'Responsabilidad civil', Limit: 3000000.0, Deductible: 0, Premium: 3100.0 }
      ],
      Beneficiaries: [{ Name: 'María López', Relationship: 'Cónyuge', Percentage: 100 }]
    }
  },

  Utilities: {
    prefix: 'UTI',
    fields: {
      ServiceAccount: {
        Number: 'SRV-445566', ServiceType: 'Electricidad', MeterNumber: 'MD-99812', Tariff: 'Doméstica 1C',
        ServiceAddress: 'Calle Roble 45, Col. Del Valle, CDMX'
      },
      Billing: {
        PeriodStart: '2026-09-15', PeriodEnd: '2026-11-15', IssueDate: '2026-11-17', DueDate: '2026-12-02',
        Currency: 'MXN', PreviousBalance: 850.0, Payments: 850.0, CurrentCharges: 1240.6, TotalDue: 1240.6
      },
      Consumption: { PreviousReading: 10450, CurrentReading: 10912, Units: 462, Unit: 'kWh', DailyAverage: 7.6 },
      ConsumptionHistory: [
        { Period: 'Jul-Sep 2026', Units: 498 },
        { Period: 'Sep-Nov 2026', Units: 462 }
      ],
      Charges: [
        { Concept: 'Energía básica', Quantity: 150, UnitPrice: 0.95, Amount: 142.5 },
        { Concept: 'Energía intermedia', Quantity: 312, UnitPrice: 1.15, Amount: 358.8 }
      ]
    }
  },

  Telecom: {
    prefix: 'TEL',
    fields: {
      Account: { Number: 'TEL-1122334', Segment: 'Residencial' },
      Plan: { Name: 'Ilimitado Plus 20GB', MonthlyFee: 499.0, DataAllowanceGB: 20, Minutes: 'Ilimitados', SMS: 'Ilimitados' },
      Billing: {
        PeriodStart: '2026-10-17', PeriodEnd: '2026-11-16', IssueDate: '2026-11-17', DueDate: '2026-12-01',
        Currency: 'MXN', PreviousBalance: 499.0, Payments: 499.0, CurrentCharges: 612.4, TotalDue: 612.4
      },
      Device: { Model: 'iPhone 16', InstallmentAmount: 899.0, InstallmentsLeft: 14 },
      Lines: [
        { Number: '55 1234 5678', Plan: 'Ilimitado Plus 20GB', DataUsedGB: 17.4, Minutes: 320, SMS: 12, Charges: 499.0 },
        { Number: '55 8765 4321', Plan: 'Básico 5GB', DataUsedGB: 5.8, Minutes: 85, SMS: 4, Charges: 113.4 }
      ],
      Charges: [
        { Concept: 'Renta mensual', Quantity: 1, UnitPrice: 499.0, Amount: 499.0 },
        { Concept: 'Datos adicionales 1GB', Quantity: 1, UnitPrice: 113.4, Amount: 113.4 }
      ]
    }
  },

  Healthcare: {
    prefix: 'SAL',
    fields: {
      Patient: { MemberID: 'AF-778812', BirthDate: '1980-01-01', BloodType: 'O+' },
      HealthPlan: { Name: 'Gastos Médicos Mayores Plus', GroupNumber: 'GRP-2201', Insurer: 'Salud Total', Deductible: 15000.0, Coinsurance: 0.1 },
      Appointment: {
        Date: '2026-11-25', Time: '10:30', Doctor: 'Dra. Laura Gómez', Specialty: 'Cardiología',
        Location: 'Hospital Central, Consultorio 405', Instructions: 'Presentarse 15 minutos antes en ayunas'
      },
      Services: [
        { Date: '2026-10-12', Code: '99213', Description: 'Consulta de especialidad', Billed: 1800.0, Covered: 1620.0, PatientAmount: 180.0 },
        { Date: '2026-10-12', Code: '93000', Description: 'Electrocardiograma', Billed: 950.0, Covered: 855.0, PatientAmount: 95.0 }
      ],
      Prescriptions: [{ Medication: 'Losartán 50 mg', Dosage: '1 tableta', Frequency: 'Cada 24 horas', Refills: 2 }]
    }
  }
};

for (const [name, { prefix, fields }] of Object.entries(verticals)) {
  const client = { ...baseClient, ...common(prefix), ...fields, ...freeSlots() };
  const missing = Object.keys(baseClient).filter(k => JSON.stringify(client[k]) !== JSON.stringify(baseClient[k]));
  if (missing.length) throw new Error(`${name} changed DataBase fields: ${missing.join(', ')}`);
  const file = path.join(DIR, `Demo ${name}.json`);
  fs.writeFileSync(file, JSON.stringify({ ...base, Clients: [client] }, null, 2) + '\n');
  console.log(`${path.relative(process.cwd(), file)}: ${Object.keys(client).length} top-level fields`);
}
